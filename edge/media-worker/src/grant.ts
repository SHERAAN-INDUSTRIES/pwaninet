/**
 * VMS-04B — playback grant (playback capability) primitives.
 *
 * Grant = `v1.<base64url(payloadJson)>.<base64url(hmacSha256)>`
 * carried in the URL path: `/p/<grant>/<relative-asset-path>`.
 *
 * Payload claims (minimal, no PII beyond opaque ids):
 *   v    token format version (1)
 *   kid  signing key id — selects the verification secret (rotation)
 *   iss  issuer  — must be 'vasto-api'
 *   aud  audience — must be 'vasto-media'
 *   sid  post share_id (UUID) the grant is bound to
 *   scope 'hls' | 'mp4' | 'media' — resource class authorized
 *   root R2 key prefix this grant may read under (issued by Django;
 *        Worker never trusts client-supplied paths outside it)
 *   ver  opaque media-version string — bound into the edge cache key so
 *        replaced media can never collide with stale cached bytes
 *   iat  issued-at (unix seconds)
 *   exp  expiration (unix seconds)
 *
 * Honest limitations (documented in PLAYBACK_GRANT_SPECIFICATION.md):
 *  - Bearer capability: whoever holds the URL can fetch until exp.
 *    It is NOT bound to a user session or IP.
 *  - Revocation is eventual: edge-cached bytes remain fetchable by any
 *    valid-grant holder until cache TTL; new grants stop at issuance.
 */

export interface GrantPayload {
  v: 1;
  kid: string;
  iss: string;
  aud: string;
  sid: string;
  scope: 'hls' | 'mp4' | 'media';
  /** R2 key prefix, e.g. "dev-uploads/media/posts/videos/253/hls/". */
  root: string;
  /**
   * Optional exact-match restriction: when present, the resolved
   * relative path must equal `only` — used for flat-directory assets
   * (progressive MP4) where a prefix grant would leak sibling objects.
   */
  only?: string;
  /** Opaque media version (e.g. "<size>-<mtime>" of master playlist). */
  ver: string;
  iat: number;
  exp: number;
}

export type GrantRejectReason =
  | 'malformed'
  | 'bad-signature'
  | 'bad-claims'
  | 'expired'
  | 'unknown-kid';

export type GrantResult =
  | { ok: true; grant: GrantPayload }
  | { ok: false; reason: GrantRejectReason };

const ISSUER = 'vasto-api';
const AUDIENCE = 'vasto-media';
const MAX_GRANT_TTL_S = 300; // 5 min — owner-mandated initial lifetime
// VMS-04D: tightened from 60s → 30s. Maximum effective authorization
// lifetime is therefore exp + skew = TTL + 30s (330s at defaults).
const CLOCK_SKEW_S = 30;

export function base64urlEncode(bytes: Uint8Array): string {
  let s = '';
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export function base64urlDecode(text: string): Uint8Array | null {
  if (!/^[A-Za-z0-9_-]+$/.test(text)) return null;
  try {
    const b64 = text.replace(/-/g, '+').replace(/_/g, '/');
    const bin = atob(b64 + '='.repeat((4 - (b64.length % 4)) % 4));
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
    return out;
  } catch {
    return null;
  }
}

export function base64urlEncodeJson(obj: unknown): string {
  return base64urlEncode(new TextEncoder().encode(JSON.stringify(obj)));
}

async function hmacKey(secret: Uint8Array): Promise<CryptoKey> {
  return crypto.subtle.importKey(
    'raw',
    secret as BufferSource,
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign', 'verify'],
  );
}

/** Sign a payload with the named key. Used by tests and (mirrored in
 *  Django) the issuer — the Worker only verifies. */
export async function signGrant(
  payload: GrantPayload,
  kid: string,
  secret: Uint8Array,
): Promise<string> {
  const body = base64urlEncodeJson({ ...payload, kid });
  const key = await hmacKey(secret);
  const sig = await crypto.subtle.sign(
    'HMAC',
    key,
    new TextEncoder().encode(body),
  );
  return `v1.${body}.${base64urlEncode(new Uint8Array(sig))}`;
}

function parsePayload(
  body: string,
): { ok: true; grant: GrantPayload } | { ok: false } {
  const raw = base64urlDecode(body);
  if (!raw) return { ok: false };
  try {
    const obj = JSON.parse(new TextDecoder().decode(raw)) as Record<
      string,
      unknown
    >;
    if (
      obj.v !== 1 ||
      typeof obj.kid !== 'string' ||
      obj.iss !== ISSUER ||
      obj.aud !== AUDIENCE ||
      typeof obj.sid !== 'string' ||
      !/^[0-9a-fA-F-]{36}$/.test(obj.sid) ||
      (obj.scope !== 'hls' && obj.scope !== 'mp4' && obj.scope !== 'media') ||
      typeof obj.root !== 'string' ||
      typeof obj.ver !== 'string' ||
      (obj.only !== undefined && typeof obj.only !== 'string') ||
      typeof obj.iat !== 'number' ||
      typeof obj.exp !== 'number'
    ) {
      return { ok: false };
    }
    return { ok: true, grant: obj as unknown as GrantPayload };
  } catch {
    return { ok: false };
  }
}

/**
 * Verify a grant token. `keys` maps kid → raw secret bytes.
 * Constant-time signature comparison via crypto.subtle.verify.
 */
export async function verifyGrant(
  token: string,
  keys: Record<string, Uint8Array>,
  nowS: number = Math.floor(Date.now() / 1000),
): Promise<GrantResult> {
  const parts = token.split('.');
  if (parts.length !== 3 || parts[0] !== 'v1') {
    return { ok: false, reason: 'malformed' };
  }
  const [, body, sigB64] = parts;
  if (!body || !sigB64) return { ok: false, reason: 'malformed' };
  const sig = base64urlDecode(sigB64);
  if (!sig) return { ok: false, reason: 'malformed' };

  const parsed = parsePayload(body);
  if (!parsed.ok) return { ok: false, reason: 'bad-claims' };
  const { grant } = parsed;

  const secret = keys[grant.kid];
  if (!secret) return { ok: false, reason: 'unknown-kid' };

  const key = await hmacKey(secret);
  const valid = await crypto.subtle.verify(
    'HMAC',
    key,
    sig as BufferSource,
    new TextEncoder().encode(body),
  );
  if (!valid) return { ok: false, reason: 'bad-signature' };

  if (grant.exp <= nowS - CLOCK_SKEW_S) {
    return { ok: false, reason: 'expired' };
  }
  if (grant.iat > nowS + CLOCK_SKEW_S) {
    return { ok: false, reason: 'bad-claims' };
  }
  if (grant.exp - grant.iat > MAX_GRANT_TTL_S || grant.exp <= grant.iat) {
    return { ok: false, reason: 'bad-claims' };
  }
  // Root must be a normalized relative prefix — no traversal, no scheme.
  if (
    !grant.root ||
    grant.root.startsWith('/') ||
    grant.root.includes('..') ||
    grant.root.includes('//') ||
    grant.root.includes('%') ||
    grant.root.includes('://')
  ) {
    return { ok: false, reason: 'bad-claims' };
  }
  if (grant.only !== undefined) {
    const only = grant.only;
    if (
      !only ||
      only.startsWith('/') ||
      only.includes('..') ||
      only.includes('//') ||
      only.includes('%') ||
      // eslint-disable-next-line no-control-regex
      /[\x00-\x1f]/.test(only) ||
      only.includes('\\') ||
      only.split('/').some((s) => s === '' || s === '.')
    ) {
      return { ok: false, reason: 'bad-claims' };
    }
  }
  return { ok: true, grant };
}
