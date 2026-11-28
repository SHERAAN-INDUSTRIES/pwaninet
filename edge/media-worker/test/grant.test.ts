import { describe, expect, it } from 'vitest';
import {
  base64urlDecode,
  base64urlEncode,
  signGrant,
  verifyGrant,
  type GrantPayload,
} from '../src/grant';

const KEY = base64urlEncode(new Uint8Array(32).fill(7));
const KEY2 = base64urlEncode(new Uint8Array(32).fill(9));
const secret = base64urlDecode(KEY)!;
const keys = { k1: secret };

function payload(over: Partial<GrantPayload> = {}): GrantPayload {
  const now = Math.floor(Date.now() / 1000);
  return {
    v: 1,
    kid: 'k1',
    iss: 'vasto-api',
    aud: 'vasto-media',
    sid: '123e4567-e89b-42d3-a456-426614174000',
    scope: 'hls',
    root: 'dev-uploads/media/posts/videos/253/hls/',
    ver: '1234-5678',
    iat: now - 10,
    exp: now + 240,
    ...over,
  };
}

describe('grant sign/verify', () => {
  it('round-trips a valid grant', async () => {
    const token = await signGrant(payload(), 'k1', secret);
    const r = await verifyGrant(token, keys);
    expect(r.ok).toBe(true);
    if (r.ok) expect(r.grant.sid).toBe(payload().sid);
  });

  it('rejects malformed tokens', async () => {
    for (const t of ['', 'x', 'v1.', 'v1.a.b.c', 'v2.aaa.bbb']) {
      const r = await verifyGrant(t, keys);
      expect(r.ok).toBe(false);
    }
  });

  it('rejects tampered payloads and signatures', async () => {
    const token = await signGrant(payload(), 'k1', secret);
    const parts = token.split('.');
    parts[1] = base64urlEncode(new TextEncoder().encode('{"v":1}'));
    expect((await verifyGrant(parts.join('.'), keys)).ok).toBe(false);
    const parts2 = token.split('.');
    parts2[2] = base64urlEncode(new Uint8Array(32).fill(1));
    expect((await verifyGrant(parts2.join('.'), keys)).ok).toBe(false);
  });

  it('rejects wrong-key signatures', async () => {
    const token = await signGrant(payload(), 'k1', base64urlDecode(KEY2)!);
    const r = await verifyGrant(token, keys);
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.reason).toBe('bad-signature');
  });

  it('supports key rotation via kid', async () => {
    const token = await signGrant(payload({ kid: 'k2' }), 'k2', base64urlDecode(KEY2)!);
    const rotated = { ...keys, k2: base64urlDecode(KEY2)! };
    expect((await verifyGrant(token, rotated)).ok).toBe(true);
    // old keyring without k2 rejects
    expect((await verifyGrant(token, keys)).ok).toBe(false);
  });

  it('rejects expired and future-dated grants', async () => {
    const now = Math.floor(Date.now() / 1000);
    const exp = await signGrant(payload({ iat: now - 7200, exp: now - 3600 }), 'k1', secret);
    expect((await verifyGrant(exp, keys)).ok).toBe(false);
    const fut = await signGrant(payload({ iat: now + 3600, exp: now + 7200 }), 'k1', secret);
    const r = await verifyGrant(fut, keys);
    expect(r.ok).toBe(false);
  });

  it('rejects bad claims: wrong iss/aud, traversal root, oversized ttl', async () => {
    const now = Math.floor(Date.now() / 1000);
    for (const over of [
      { iss: 'evil' },
      { aud: 'other' },
      { root: '../etc/' },
      { root: 'a//b' },
      { root: 'https://x/' },
      { sid: 'not-a-uuid' },
      { iat: now, exp: now + 100_000 },
    ]) {
      const t = await signGrant(payload(over as Partial<GrantPayload>), 'k1', secret);
      expect((await verifyGrant(t, keys)).ok).toBe(false);
    }
  });
});
