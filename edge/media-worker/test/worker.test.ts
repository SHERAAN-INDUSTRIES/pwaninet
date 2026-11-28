import { describe, expect, it, beforeEach } from 'vitest';
import worker from '../src/index';
import { signGrant, base64urlEncode, base64urlDecode, type GrantPayload } from '../src/grant';

const SECRET = base64urlDecode(base64urlEncode(new Uint8Array(32).fill(3)))!;
const GRANT_KEYS = JSON.stringify({ k1: base64urlEncode(SECRET) });
const ORIGIN = 'https://app-dev.pwaninet.app';

class FakeR2 {
  objects = new Map<string, { body: string | Uint8Array; size: number; etag: string }>();
  puts: string[] = [];
  async head(key: string) {
    const o = this.objects.get(key);
    return o ? { key, size: o.size, httpEtag: o.etag, uploaded: new Date() } : null;
  }
  async get(key: string, opts?: { range?: { offset: number; length: number } }) {
    const o = this.objects.get(key);
    if (!o) return null;
    let body: BodyInit = o.body;
    let range: { offset: number; length: number } | undefined;
    if (opts?.range) {
      const { offset, length } = opts.range;
      const bytes = typeof o.body === 'string' ? new TextEncoder().encode(o.body) : o.body;
      body = bytes.slice(offset, offset + length);
      range = { offset, length };
    }
    return {
      key, body, size: o.size, httpEtag: o.etag, range,
      text: async () => (typeof o.body === 'string' ? o.body : new TextDecoder().decode(o.body)),
    } as unknown as R2ObjectBody;
  }
  async put(key: string) { this.puts.push(key); }
}

function makeEnv(r2: FakeR2) {
  return {
    PRIVATE_MEDIA: r2 as unknown as R2Bucket,
    GRANT_KEYS,
    ALLOWED_ORIGINS: ORIGIN,
    SEGMENT_CACHE_TTL: '3600',
    MANIFEST_CACHE_TTL: '60',
  };
}

const NOW = Math.floor(Date.now() / 1000);
function grantPayload(over: Partial<GrantPayload> = {}): GrantPayload {
  return {
    v: 1, kid: 'k1', iss: 'vasto-api', aud: 'vasto-media',
    sid: '123e4567-e89b-42d3-a456-426614174000', scope: 'hls',
    root: 'dev-uploads/media/posts/videos/253/hls/', ver: 'v1',
    iat: NOW - 10, exp: NOW + 240, ...over,
  };
}

async function token(over: Partial<GrantPayload> = {}) {
  return signGrant(grantPayload(over), 'k1', SECRET);
}

const MASTER = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n240p/index.m3u8\n';
const SEG = new Uint8Array(100).fill(1);

let r2: FakeR2;
beforeEach(() => {
  r2 = new FakeR2();
  r2.objects.set('dev-uploads/media/posts/videos/253/hls/master.m3u8', { body: MASTER, size: MASTER.length, etag: '"m1"' });
  r2.objects.set('dev-uploads/media/posts/videos/253/hls/240p/index.m3u8', { body: MASTER, size: MASTER.length, etag: '"v1"' });
  r2.objects.set('dev-uploads/media/posts/videos/253/hls/240p/seg00000.ts', { body: SEG, size: SEG.length, etag: '"s1"' });
  r2.objects.set('dev-uploads/media/posts/videos/253/file.mp4', { body: 'MP4DATA', size: 7, etag: '"p1"' });
});

function req(path: string, init?: RequestInit) {
  return new Request(`https://media.test${path}`, init);
}

describe('worker fetch', () => {
  it('serves a valid HLS manifest with correct MIME and no-store', async () => {
    const t = await token();
    const res = await worker.fetch(req(`/p/${t}/master.m3u8`), makeEnv(r2));
    expect(res.status).toBe(200);
    expect(res.headers.get('Content-Type')).toBe('application/vnd.apple.mpegurl');
    expect(res.headers.get('Cache-Control')).toBe('private, no-store');
    expect(await res.text()).toBe(MASTER);
  });

  it('serves segments with video/mp2t', async () => {
    const t = await token();
    const res = await worker.fetch(req(`/p/${t}/240p/seg00000.ts`), makeEnv(r2));
    expect(res.status).toBe(200);
    expect(res.headers.get('Content-Type')).toBe('video/mp2t');
  });

  it('rejects forged/expired/wrong-post grants', async () => {
    const env = makeEnv(r2);
    const bad = await token();
    const parts = bad.split('.');
    parts[1] = parts[1]!.slice(0, -2) + 'xx';
    expect((await worker.fetch(req(`/p/${parts.join('.')} /master.m3u8`.replace(' ','')), env)).status).toBe(403);
    const exp = await token({ iat: NOW - 7200, exp: NOW - 3600 });
    expect((await worker.fetch(req(`/p/${exp}/master.m3u8`), env)).status).toBe(403);
    // grant bound to post 253 cannot read post 999's tree — path under
    // its own root resolves only within root; a path escaping root is
    // impossible by construction, but a grant for a different root
    // simply maps elsewhere.
    const other = await token({ root: 'dev-uploads/media/posts/videos/999/hls/' });
    const res = await worker.fetch(req(`/p/${other}/master.m3u8`), env);
    expect(res.status).toBe(404); // key doesn't exist under 999
  });

  it('rejects path traversal and bad extensions', async () => {
    const t = await token();
    const env = makeEnv(r2);
    for (const p of ['../secret.ts', '240p/../../x.ts', 'a b.ts', 'x.php', 'x%2e%2ets', '/abs.ts']) {
      const res = await worker.fetch(req(`/p/${t}/${p}`), env);
      expect([403, 404]).toContain(res.status);
    }
  });

  it('enforces hls scope', async () => {
    const t = await token({ scope: 'mp4', root: 'dev-uploads/media/posts/videos/253/' });
    const env = makeEnv(r2);
    const ok = await worker.fetch(req(`/p/${t}/file.mp4`), env);
    expect(ok.status).toBe(200);
    const no = await worker.fetch(req(`/p/${t}/hls/master.m3u8`), env);
    expect(no.status).toBe(404);
  });

  it('handles Range requests with 206/416', async () => {
    const t = await token({ scope: 'mp4', root: 'dev-uploads/media/posts/videos/253/' });
    const env = makeEnv(r2);
    const r206 = await worker.fetch(req(`/p/${t}/file.mp4`, { headers: { Range: 'bytes=0-3' } }), env);
    expect(r206.status).toBe(206);
    expect(r206.headers.get('Content-Range')).toBe('bytes 0-3/7');
    expect(await r206.text()).toBe('MP4D');
    const r416 = await worker.fetch(req(`/p/${t}/file.mp4`, { headers: { Range: 'bytes=99-100' } }), env);
    expect(r416.status).toBe(416);
    expect(r416.headers.get('Content-Range')).toBe('bytes */7');
  });

  it('returns 304 on If-None-Match', async () => {
    const t = await token();
    const env = makeEnv(r2);
    const res = await worker.fetch(req(`/p/${t}/master.m3u8`, { headers: { 'If-None-Match': '"m1"' } }), env);
    expect(res.status).toBe(304);
  });

  it('HEAD returns metadata without body', async () => {
    const t = await token();
    const res = await worker.fetch(req(`/p/${t}/master.m3u8`, { method: 'HEAD' }), makeEnv(r2));
    expect(res.status).toBe(200);
    expect(res.headers.get('Content-Length')).toBe(String(MASTER.length));
    expect(await res.text()).toBe('');
  });

  it('CORS only for allowlisted origins', async () => {
    const t = await token();
    const env = makeEnv(r2);
    const good = await worker.fetch(req(`/p/${t}/master.m3u8`, { headers: { Origin: ORIGIN } }), env);
    expect(good.headers.get('Access-Control-Allow-Origin')).toBe(ORIGIN);
    const bad = await worker.fetch(req(`/p/${t}/master.m3u8`, { headers: { Origin: 'https://evil.example' } }), env);
    expect(bad.headers.get('Access-Control-Allow-Origin')).toBeNull();
    const pre = await worker.fetch(req(`/p/${t}/master.m3u8`, { method: 'OPTIONS', headers: { Origin: ORIGIN } }), env);
    expect(pre.status).toBe(204);
  });

  it('rejects unsafe manifests', async () => {
    r2.objects.set('dev-uploads/media/posts/videos/253/hls/evil.m3u8', {
      body: '#EXTM3U\nhttps://evil.example/x.ts\n', size: 40, etag: '"e"',
    });
    const t = await token();
    const res = await worker.fetch(req(`/p/${t}/evil.m3u8`), makeEnv(r2));
    expect(res.status).toBe(403);
  });

  it('rejects unknown methods and malformed paths', async () => {
    const env = makeEnv(r2);
    expect((await worker.fetch(req('/p/x/y.ts', { method: 'POST' }), env)).status).toBe(405);
    expect((await worker.fetch(req('/nope'), env)).status).toBe(404);
  });
});
