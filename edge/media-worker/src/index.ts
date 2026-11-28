/**
 * VMS-04B — Vasto authorized edge media worker.
 *
 * Route:  GET|HEAD /p/<grant>/<relative-asset-path>
 *         OPTIONS /p/<grant>/<path>   (CORS preflight)
 *
 * Every request is authorized BEFORE any cache lookup or R2 read.
 * Cached bytes are only served to requests presenting a valid grant
 * bound to the same post root + media version.
 *
 * Cache strategy:
 *  - Edge cache key = scope|root|ver|relPath — NEVER the grant itself
 *    (hit ratio) and never user identity.
 *  - Only full-object GET 200s are cached; Range requests bypass the
 *    cache and go straight to R2 (no partial-response poisoning).
 *  - Manifests are body-validated on cache miss (bounded read) and
 *    cached briefly; segments cache long.
 */
import { verifyGrant, base64urlDecode, type GrantPayload } from './grant';
import {
  isManifest,
  manifestIsSafe,
  mimeFor,
  resolveObjectKey,
  scopeAllows,
} from './keys';

interface Env {
  PRIVATE_MEDIA: R2Bucket;
  /** JSON: { "k1": "<base64url secret>", ... } — rotation-ready. */
  GRANT_KEYS: string;
  ALLOWED_ORIGINS?: string;
  SEGMENT_CACHE_TTL?: string;
  MANIFEST_CACHE_TTL?: string;
}

const MANIFEST_MAX_BYTES = 256 * 1024;
const CACHE_NAME = 'vasto-media-v1';

function jsonError(status: number, body: string): Response {
  return new Response(body, {
    status,
    headers: { 'Content-Type': 'text/plain; charset=utf-8' },
  });
}

function loadKeys(env: Env): Record<string, Uint8Array> | null {
  try {
    const raw = JSON.parse(env.GRANT_KEYS) as Record<string, string>;
    const out: Record<string, Uint8Array> = {};
    for (const [kid, b64] of Object.entries(raw)) {
      const bytes = base64urlDecode(b64);
      if (bytes) out[kid] = bytes;
    }
    return Object.keys(out).length ? out : null;
  } catch {
    return null;
  }
}

function allowedOrigin(req: Request, env: Env): string | null {
  const origins = (env.ALLOWED_ORIGINS ?? '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  const origin = req.headers.get('Origin');
  if (origin && origins.includes(origin)) return origin;
  return null;
}

function corsHeaders(
  req: Request,
  env: Env,
): Record<string, string> {
  const origin = allowedOrigin(req, env);
  if (!origin) return {};
  return {
    'Access-Control-Allow-Origin': origin,
    'Access-Control-Allow-Methods': 'GET, HEAD, OPTIONS',
    'Access-Control-Allow-Headers': 'Range, If-None-Match, If-Range',
    'Access-Control-Expose-Headers': 'Content-Range, ETag, Accept-Ranges',
    'Access-Control-Max-Age': '86400',
    Vary: 'Origin',
  };
}

function baseHeaders(
  key: string,
  etag: string,
  cacheControl: string,
  req: Request,
  env: Env,
  extra: Record<string, string> = {},
): Record<string, string> {
  return {
    'Content-Type': mimeFor(key),
    'Accept-Ranges': 'bytes',
    ETag: etag,
    'Cache-Control': cacheControl,
    'X-Content-Type-Options': 'nosniff',
    ...corsHeaders(req, env),
    ...extra,
  };
}

/** Deterministic edge cache key — grant-free, version-bound. */
function cacheKeyUrl(grant: GrantPayload, relPath: string): string {
  const parts = [
    grant.scope,
    grant.root,
    grant.ver,
    relPath,
  ].join('|');
  // Keep the cache namespace opaque; length is bounded by path rules.
  return `https://media-edge-cache.internal/${encodeURIComponent(parts)}`;
}

function cacheTtl(env: Env, key: string): number {
  const isManifestKey = isManifest(key);
  const raw = isManifestKey
    ? env.MANIFEST_CACHE_TTL
    : env.SEGMENT_CACHE_TTL;
  const n = Number(raw);
  return Number.isFinite(n) && n > 0
    ? n
    : isManifestKey
      ? 300
      : 7_776_000;
}

/** Browser-facing policy: conservative no-store for authorized media. */
const BROWSER_CACHE = 'private, no-store';

interface RangeSpec {
  offset: number;
  length: number | 'open';
}

/** Parse a single `bytes=` range. Multi-range is rejected (416 path). */
function parseRange(header: string | null, size: number): RangeSpec | 'invalid' | 'none' {
  if (!header) return 'none';
  const m = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!m) return 'invalid';
  const [, startS, endS] = m;
  if (startS === '' && endS === '') return 'invalid';
  if (startS === '') {
    // suffix range: last N bytes
    const n = Number(endS);
    if (!Number.isFinite(n) || n <= 0) return 'invalid';
    const length = Math.min(n, size);
    return { offset: size - length, length };
  }
  const start = Number(startS);
  if (!Number.isFinite(start) || start < 0 || start >= size) return 'invalid';
  if (endS === '') return { offset: start, length: 'open' };
  const end = Number(endS);
  if (!Number.isFinite(end) || end < start) return 'invalid';
  return { offset: start, length: Math.min(end - start + 1, size - start) };
}

async function serveHead(
  env: Env,
  key: string,
  req: Request,
  grant: GrantPayload,
): Promise<Response> {
  const obj = await env.PRIVATE_MEDIA.head(key);
  if (!obj) return jsonError(404, 'not found');
  const etag = obj.httpEtag;
  const inm = req.headers.get('If-None-Match');
  if (inm && inm === etag) {
    return new Response(null, {
      status: 304,
      headers: baseHeaders(key, etag, BROWSER_CACHE, req, env),
    });
  }
  return new Response(null, {
    status: 200,
    headers: baseHeaders(key, etag, BROWSER_CACHE, req, env, {
      'Content-Length': String(obj.size),
    }),
  });
}

async function serveRange(
  env: Env,
  key: string,
  req: Request,
  grant: GrantPayload,
): Promise<Response> {
  // Probe size first for correct 416 semantics.
  const head = await env.PRIVATE_MEDIA.head(key);
  if (!head) return jsonError(404, 'not found');
  const size = head.size;
  const spec = parseRange(req.headers.get('Range'), size);
  if (spec === 'invalid') {
    return new Response(null, {
      status: 416,
      headers: baseHeaders(key, head.httpEtag, BROWSER_CACHE, req, env, {
        'Content-Range': `bytes */${size}`,
      }),
    });
  }
  if (spec === 'none') {
    // No Range header — treat as full GET (still bypasses edge cache here;
    // callers route non-range GETs through serveCachedGet).
    return serveFullR2(env, key, req, grant, head);
  }
  const length =
    spec.length === 'open' ? size - spec.offset : spec.length;
  const obj = await env.PRIVATE_MEDIA.get(key, {
    range: { offset: spec.offset, length },
  });
  if (!obj) return jsonError(404, 'not found');
  const etag = obj.httpEtag || head.httpEtag;
  return new Response(obj.body, {
    status: 206,
    headers: baseHeaders(key, etag, BROWSER_CACHE, req, env, {
      'Content-Length': String(length),
      'Content-Range': `bytes ${spec.offset}-${spec.offset + length - 1}/${size}`,
    }),
  });
}

async function serveFullR2(
  env: Env,
  key: string,
  req: Request,
  grant: GrantPayload,
  head?: R2Object,
): Promise<Response> {
  const meta = head ?? (await env.PRIVATE_MEDIA.head(key));
  if (!meta) return jsonError(404, 'not found');
  const etag = meta.httpEtag;
  const inm = req.headers.get('If-None-Match');
  if (inm && inm === etag) {
    return new Response(null, {
      status: 304,
      headers: baseHeaders(key, etag, BROWSER_CACHE, req, env),
    });
  }
  const obj = await env.PRIVATE_MEDIA.get(key);
  if (!obj) return jsonError(404, 'not found');

  // Manifest bodies are validated before serving or caching.
  if (isManifest(key)) {
    if (obj.size > MANIFEST_MAX_BYTES) {
      return jsonError(502, 'manifest too large');
    }
    const text = await obj.text();
    if (!manifestIsSafe(text)) {
      return jsonError(403, 'manifest rejected');
    }
    const res = new Response(text, {
      status: 200,
      headers: baseHeaders(key, etag, BROWSER_CACHE, req, env, {
        'Content-Length': String(obj.size),
      }),
    });
    await cachePut(env, grant, key, res);
    return res;
  }

  const res = new Response(obj.body, {
    status: 200,
    headers: baseHeaders(key, etag, BROWSER_CACHE, req, env, {
      'Content-Length': String(obj.size),
    }),
  });
  await cachePut(env, grant, key, res);
  return res;
}

function edgeCache(): Cache | null {
  // `caches` only exists inside the Workers runtime.
  return typeof caches !== 'undefined' ? caches.default : null;
}

async function cachePut(
  env: Env,
  grant: GrantPayload,
  key: string,
  res: Response,
): Promise<void> {
  try {
    const cache = edgeCache();
    if (!cache) return;
    const rel = key.startsWith(grant.root)
      ? key.slice(grant.root.length)
      : key;
    const cacheUrl = cacheKeyUrl(grant, rel);
    const ttl = cacheTtl(env, key);
    const toCache = new Response(res.clone().body, {
      status: res.status,
      headers: {
        ...Object.fromEntries(res.headers.entries()),
        // Edge copy TTL only — browser-facing header stays no-store.
        'Cache-Control': `public, max-age=${ttl}`,
      },
    });
    await cache.put(new Request(cacheUrl), toCache);
  } catch {
    /* cache failures must never break playback */
  }
}

async function serveCachedGet(
  env: Env,
  key: string,
  req: Request,
  grant: GrantPayload,
): Promise<Response> {
  const rel = key.startsWith(grant.root)
    ? key.slice(grant.root.length)
    : key;
  const cacheUrl = cacheKeyUrl(grant, rel);
  const cache = edgeCache();
  const hit = cache ? await cache.match(new Request(cacheUrl)) : null;
  if (hit) {
    const etag = hit.headers.get('ETag') ?? '';
    const inm = req.headers.get('If-None-Match');
    if (inm && inm === etag) {
      return new Response(null, {
        status: 304,
        headers: baseHeaders(key, etag, BROWSER_CACHE, req, env),
      });
    }
    // Re-wrap: edge copy carries public TTL; strip it for the browser.
    const headers = new Headers(hit.headers);
    headers.set('Cache-Control', BROWSER_CACHE);
    headers.set('Content-Type', mimeFor(key));
    for (const [k, v] of Object.entries(corsHeaders(req, env))) {
      headers.set(k, v);
    }
    return new Response(hit.body, { status: 200, headers });
  }
  return serveFullR2(env, key, req, grant);
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    const cors = corsHeaders(req, env);

    if (req.method === 'OPTIONS') {
      return new Response(null, {
        status: 204,
        headers: {
          ...cors,
          'Access-Control-Allow-Methods': 'GET, HEAD, OPTIONS',
          'Access-Control-Allow-Headers':
            'Range, If-None-Match, If-Range',
          'Access-Control-Max-Age': '86400',
        },
      });
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      return jsonError(405, 'method not allowed');
    }

    // Path shape: /p/<grant>/<rel...>
    const m = /^\/p\/([A-Za-z0-9_.-]+)\/(.+)$/.exec(url.pathname);
    if (!m) return jsonError(404, 'not found');
    const [, grantToken, rawRel] = m;
    // Percent-decode once, then validate — encoded traversal (%2e%2e)
    // decodes to '..' and is rejected by resolveObjectKey.
    let relPath: string;
    try {
      relPath = decodeURIComponent(rawRel);
    } catch {
      return jsonError(404, 'not found');
    }

    const keys = loadKeys(env);
    if (!keys) return jsonError(503, 'unavailable');

    const verified = await verifyGrant(grantToken, keys);
    if (!verified.ok) {
      // Deliberately generic — no oracle on which check failed.
      return jsonError(403, 'forbidden');
    }
    const grant = verified.grant;

    const resolved = resolveObjectKey(grant.root, relPath);
    if (!resolved.ok || !scopeAllows(grant.scope, resolved.key)) {
      return jsonError(404, 'not found');
    }
    // Exact-object grants (flat-dir assets like progressive MP4) allow
    // precisely one relative path — sibling objects stay unreachable.
    if (grant.only !== undefined) {
      const rel = resolved.key.startsWith(grant.root)
        ? resolved.key.slice(grant.root.length)
        : resolved.key;
      if (rel !== grant.only) return jsonError(404, 'not found');
    }
    const key = resolved.key;

    try {
      if (req.method === 'HEAD') {
        return await serveHead(env, key, req, grant);
      }
      const rangeHeader = req.headers.get('Range');
      if (rangeHeader) {
        return await serveRange(env, key, req, grant);
      }
      return await serveCachedGet(env, key, req, grant);
    } catch {
      return jsonError(500, 'internal error');
    }
  },
};
