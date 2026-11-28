/**
 * VMS-04B — strict asset-path → R2-key resolution.
 *
 * The client supplies only a relative path under the grant's `root`.
 * The Worker constructs the object key itself — client input is never
 * concatenated raw. Every segment is validated; extension allowlist
 * keeps the surface to media objects only.
 */

const ALLOWED_EXT = new Set(['.m3u8', '.ts', '.mp4', '.m4s', '.mp4']);
const MAX_DEPTH = 6;
const MAX_PATH_LEN = 512;

export type KeyResult = { ok: true; key: string } | { ok: false };

/**
 * Resolve `<root>/<relPath>` where relPath came from the URL after the
 * grant segment. Rejects traversal, absolute paths, odd characters,
 * disallowed extensions and excessive depth.
 */
export function resolveObjectKey(root: string, relPath: string): KeyResult {
  if (!relPath || relPath.length > MAX_PATH_LEN) return { ok: false };
  if (relPath.startsWith('/') || relPath.includes('\\')) return { ok: false };
  // Control characters only — spaces, '%', '?', '#' are legal inside
  // object keys once percent-decoded (Django quote()s filenames).
  // Traversal is rejected by the segment check below.
  // eslint-disable-next-line no-control-regex
  if (/[\x00-\x1f]/.test(relPath)) return { ok: false };
  if (relPath.split('/').some((s) => s === '' || s === '.' || s === '..')) {
    return { ok: false };
  }
  const depth = relPath.split('/').length;
  if (depth > MAX_DEPTH) return { ok: false };
  const lower = relPath.toLowerCase();
  const dot = lower.lastIndexOf('.');
  const ext = dot >= 0 ? lower.slice(dot) : '';
  if (!ALLOWED_EXT.has(ext)) return { ok: false };
  // Scope check: 'hls' grants may only read under an hls tree; 'mp4'
  // grants only media files. 'media' allows both.
  const key = `${root}${relPath}`;
  return { ok: true, key };
}

/** Scope enforcement on top of path shape. */
export function scopeAllows(scope: string, key: string): boolean {
  if (scope === 'media') return true;
  if (scope === 'hls') return key.includes('/hls/');
  if (scope === 'mp4') return /\.(mp4|m4s)$/i.test(key);
  return false;
}

export function mimeFor(key: string): string {
  const lower = key.toLowerCase();
  if (lower.endsWith('.m3u8')) return 'application/vnd.apple.mpegurl';
  if (lower.endsWith('.ts')) return 'video/mp2t';
  if (lower.endsWith('.mp4') || lower.endsWith('.m4s')) return 'video/mp4';
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.webp')) return 'image/webp';
  if (lower.endsWith('.gif')) return 'image/gif';
  return 'application/octet-stream';
}

/** True for playlist bodies that need manifest validation. */
export function isManifest(key: string): boolean {
  return key.toLowerCase().endsWith('.m3u8');
}

const MANIFEST_MAX_BYTES = 256 * 1024;

/**
 * Validate an HLS playlist body: every non-comment URI line must be a
 * relative path with no scheme, no '..' and no leading '/'. Returns
 * false on anything suspicious — playlists are small, bounded read.
 */
export function manifestIsSafe(text: string): boolean {
  if (text.length > MANIFEST_MAX_BYTES) return false;
  for (const rawLine of text.split('\n')) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#')) continue;
    // URI line (EXT-X-MAP URI=..., EXT-X-KEY URI=..., or bare segment)
    let uri = line;
    const attr = line.match(/URI="([^"]+)"/i);
    if (attr) uri = attr[1] ?? '';
    if (/^https?:\/\//i.test(uri) || uri.startsWith('//')) return false;
    if (uri.includes('..') || uri.startsWith('/') || uri.includes('\\')) {
      return false;
    }
    if (/[\s]/.test(uri)) return false;
  }
  return true;
}
