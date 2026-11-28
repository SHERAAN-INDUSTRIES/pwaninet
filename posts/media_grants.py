"""VMS-04C — playback grant issuance and media classification.

Issues the `v1.<b64payload>.<b64hmac>` bearer grants verified by the
`vasto-media-edge` Cloudflare Worker (edge/media-worker/src/grant.ts).
The token format MUST stay identical on both sides — see
PLAYBACK_GRANT_SPECIFICATION.md (docs/media-streaming/vms-04b/).

Configuration (env, never committed):
  MEDIA_GRANT_KEYS    JSON {"k1": "<base64url 256-bit secret>", ...}
  MEDIA_GRANT_KEY_ID  current signing kid (default 'k1')
  MEDIA_GRANT_TTL_S   grant lifetime, default 300 (5 min — owner-mandated
                      initial lifetime, enforced here AND in the Worker)
  MEDIA_EDGE_BASE     e.g. https://media-dev.pwaninet.app (no trailing /)
  PRIVATE_MEDIA_BUCKET / PRIVATE_MEDIA_LOCATION — private bucket + key
                      prefix mirroring the public layout (default: reuse
                      the home_media_s3 location so migrated objects keep
                      identical relative keys).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import posixpath
import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote

from django.conf import settings

logger = logging.getLogger('posts.media_grants')

ISSUER = 'vasto-api'
AUDIENCE = 'vasto-media'
MAX_GRANT_TTL_S = 300  # hard ceiling — matches Worker verifier
_UUID_RE = re.compile(
    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-'
    r'[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
)


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def grant_keys() -> dict[str, bytes]:
    """kid -> raw secret bytes. Empty dict when unconfigured."""
    raw = getattr(settings, 'MEDIA_GRANT_KEYS', '') or ''
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    out = {}
    for kid, b64 in parsed.items():
        try:
            out[kid] = base64.urlsafe_b64decode(b64 + '=' * (-len(b64) % 4))
        except Exception:
            continue
    return out


def grant_ttl() -> int:
    try:
        ttl = int(getattr(settings, 'MEDIA_GRANT_TTL_S', 300))
    except (TypeError, ValueError):
        ttl = 300
    return max(30, min(ttl, MAX_GRANT_TTL_S))


def edge_base() -> str:
    return (getattr(settings, 'MEDIA_EDGE_BASE', '') or '').rstrip('/')


def grants_configured() -> bool:
    return bool(edge_base() and grant_keys())


def private_key_prefix() -> str:
    """Bucket-key prefix for edge-delivered media objects.

    Video/HLS objects are uploaded by the transcoding pipeline directly
    to `{MEDIA_ROOT-relative path}` under a literal `media/` prefix in
    the bucket (posts/tasks.py) — NOT under the django-storages
    `location` used for composer uploads. Override with
    PRIVATE_MEDIA_LOCATION if the private bucket uses another layout.
    """
    explicit = getattr(settings, 'PRIVATE_MEDIA_LOCATION', '') or ''
    if explicit:
        return explicit.strip('/')
    return 'media'


def _sign(payload: dict, kid: str, secret: bytes) -> str:
    body = _b64e(json.dumps(payload, separators=(',', ':')).encode())
    sig = hmac.new(secret, body.encode(), hashlib.sha256).digest()
    return f'v1.{body}.{_b64e(sig)}'


def issue_grant(
    *,
    share_id: str,
    scope: str,
    root: str,
    ver: str,
    only: Optional[str] = None,
    now: Optional[int] = None,
) -> Optional[str]:
    """Return a signed grant token, or None when unconfigured."""
    keys = grant_keys()
    kid = getattr(settings, 'MEDIA_GRANT_KEY_ID', 'k1') or 'k1'
    secret = keys.get(kid)
    if secret is None or not edge_base():
        logger.warning('playback grant requested but media grants unconfigured')
        return None
    now = int(time.time()) if now is None else now
    ttl = grant_ttl()
    payload = {
        'v': 1, 'kid': kid, 'iss': ISSUER, 'aud': AUDIENCE,
        'sid': share_id, 'scope': scope, 'root': root, 'ver': ver,
        'iat': now, 'exp': now + ttl,
    }
    if only:
        payload['only'] = only
    return _sign(payload, kid, secret)


def media_version(source) -> str:
    """Opaque immutable-version token bound into edge cache keys.

    Conservative: any post update bumps `updated_at`; the video byte
    size distinguishes re-uploads that keep the timestamp. This is a
    cache-correctness signal, not a cryptographic commit — documented
    in CACHE_AND_REVOCATION_IMPLEMENTATION.md.
    """
    try:
        size = source.video.size if source.video else 0
    except Exception:
        size = 0
    raw = (
        f'{source.pk}|{source.hls_playlist or ""}|'
        f'{source.updated_at.isoformat()}|{size}'
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def hls_root(source) -> Optional[str]:
    """Private-bucket key prefix covering the post's HLS tree."""
    playlist = (source.hls_playlist or '').replace('\\', '/')
    if not playlist or playlist.startswith(('http://', 'https://')):
        return None
    base = posixpath.dirname(playlist)
    if not base or base in ('.', '/'):
        return None
    return f'{private_key_prefix()}/{base}/'


def mp4_object(source) -> Optional[str]:
    """Bucket-relative object name for the progressive MP4, or None.

    VMS-04E-FINAL: for posts whose HLS tree lives under an immutable
    ``versions/<ver>/`` directory, the raw source is stored beside it as
    ``source<ext>`` — the ``.edge-ready`` marker records the exact object
    name, so the grant pins immutable bytes rather than the legacy flat
    ``posts/videos/<file>`` key that a re-upload can overwrite.

    Legacy posts (no versioned playlist, or markers written before the
    ``source`` claim existed) fall back to the flat video name — those
    objects were mirrored flat by earlier pipeline versions.

    Video files live in a FLAT directory shared by all posts
    (posts/videos/<file>.mp4), so prefix-less exact-object `only`
    claims are used — a prefix grant here would leak sibling posts'
    originals.
    """
    video = getattr(source, 'get_video_for_feed', None)
    name = (getattr(video, 'name', '') or '').replace('\\', '/')
    if not name or name.startswith(('http://', 'https://')):
        return None
    if not name.lower().endswith(('.mp4', '.m4s')):
        return None
    playlist = (source.hls_playlist or '').replace('\\', '/')
    if '/versions/' in playlist:
        marker = edge_marker(source)
        source_rel = (marker or {}).get('source')
        if isinstance(source_rel, str) and source_rel:
            name = source_rel
    # Mirror the Worker `only`-claim validation — an unservable name
    # must not produce a grant (HLS remains the primary path anyway).
    segments = name.split('/')
    if (
        '..' in segments
        or any(s in ('', '.') for s in segments)
        or name.startswith('/')
        or '%' in name
        or '\\' in name
        or any(ord(ch) < 32 for ch in name)
    ):
        return None
    return name


def edge_readiness(source) -> str:
    """Authoritative edge-readiness contract (VMS-04E).

    Returns one of:
      'ready'   — the `.edge-ready` marker exists in the private bucket.
                  The marker is written LAST by the transcode task, only
                  after every HLS object and the raw source have been
                  mirrored, so its presence proves a COMPLETE immutable
                  version tree — not merely that master.m3u8 exists.
      'absent'  — marker (or playlist) verifiably missing → edge assets
                  unavailable; clients should use the proxy.
      'unknown' — no private bucket configured or the storage check
                  itself failed → temporary infrastructure condition.

    Legacy posts migrated before markers existed fall back to a
    master.m3u8 HEAD — but ONLY for explicitly identified legacy assets:
    playlists that do NOT live under an immutable ``versions/<ver>/``
    directory. Every newly versioned tree MUST carry the marker; a
    missing marker there means failed/incomplete processing, not a
    legacy asset, and returns 'absent'.
    """
    bucket = getattr(settings, 'PRIVATE_MEDIA_BUCKET', '') or ''
    if not bucket:
        return 'unknown' if grants_configured() else 'ready'
    playlist = (source.hls_playlist or '').replace('\\', '/')
    if not playlist or playlist.startswith(('http://', 'https://')):
        return 'absent'
    base_key = f'{private_key_prefix()}/{playlist}'
    marker_key = base_key.rsplit('/', 1)[0] + '/.edge-ready'
    versioned = '/versions/' in playlist
    now = time.time()
    cache_key = marker_key
    cached = _READY_CACHE.get(cache_key)
    if cached and now - cached[0] < _READY_TTL_S:
        return cached[1]
    try:
        import boto3
        from botocore.exceptions import ClientError
        s3 = boto3.client('s3', **getattr(settings, 'R2_BOTO3_CONFIG', {}))
        try:
            s3.head_object(Bucket=bucket, Key=marker_key)
            result = 'ready'
        except ClientError:
            if versioned:
                # Newly versioned media without a marker is incomplete —
                # the master-playlist fallback is reserved for legacy
                # (non-versioned) trees only.
                result = 'absent'
            else:
                # No marker — legacy/migrated tree. Accept master.m3u8
                # as a weaker-but-compatible readiness signal.
                try:
                    s3.head_object(Bucket=bucket, Key=base_key)
                    result = 'ready'
                except ClientError:
                    result = 'absent'
        except Exception:
            result = 'unknown'
    except Exception as exc:
        logger.info('edge readiness check failed for %s: %s', marker_key, exc)
        result = 'unknown'
    _ready_cache_trim()
    _READY_CACHE[cache_key] = (now, result)
    return result


def _marker_key_for(source) -> Optional[str]:
    bucket = getattr(settings, 'PRIVATE_MEDIA_BUCKET', '') or ''
    if not bucket:
        return None
    playlist = (getattr(source, 'hls_playlist', '') or '').replace('\\', '/')
    if not playlist or playlist.startswith(('http://', 'https://')):
        return None
    base_key = f'{private_key_prefix()}/{playlist}'
    return base_key.rsplit('/', 1)[0] + '/.edge-ready'


def edge_marker(source) -> Optional[dict]:
    """Parsed ``.edge-ready`` marker body, or None when absent/unreadable.

    The marker is written LAST by the transcode task after the private
    tree is verified, and carries the immutable versioned source object
    name under ``source``. Cached briefly alongside readiness; a missing
    marker is not cached (processing may complete moments later).
    """
    marker_key = _marker_key_for(source)
    if not marker_key:
        return None
    now = time.time()
    cached = _MARKER_CACHE.get(marker_key)
    if cached and now - cached[0] < _READY_TTL_S:
        return cached[1]
    try:
        import boto3
        import json as _json
        s3 = boto3.client('s3', **getattr(settings, 'R2_BOTO3_CONFIG', {}))
        bucket = getattr(settings, 'PRIVATE_MEDIA_BUCKET', '')
        body = s3.get_object(Bucket=bucket, Key=marker_key)['Body'].read()
        data = _json.loads(body.decode('utf-8'))
        result = data if isinstance(data, dict) else None
    except Exception:
        result = None
    if result is not None:
        if len(_MARKER_CACHE) > _READY_CACHE_MAX:
            _MARKER_CACHE.clear()
        _MARKER_CACHE[marker_key] = (now, result)
    return result


def edge_ready(source) -> bool:
    """Backward-compatible boolean wrapper around edge_readiness()."""
    return edge_readiness(source) == 'ready'


_READY_CACHE: dict[str, tuple[float, str]] = {}
_MARKER_CACHE: dict[str, tuple[float, dict]] = {}
_READY_TTL_S = 60
_READY_CACHE_MAX = 512


def _ready_cache_trim():
    if len(_READY_CACHE) > _READY_CACHE_MAX:
        for k in list(_READY_CACHE)[: _READY_CACHE_MAX // 2]:
            _READY_CACHE.pop(k, None)


def playback_urls(source, share_id: str) -> Optional[dict]:
    """Build {hls_url, mp4_url, expires_at} edge descriptors, or None."""
    if not grants_configured():
        return None
    if not edge_ready(source):
        return None
    ver = media_version(source)
    now = int(time.time())
    expires = now + grant_ttl()
    out = {
        'hls_url': None,
        'mp4_url': None,
        'expires_at': expires,
        'media_version': ver,
    }

    root = hls_root(source)
    if root:
        token = issue_grant(
            share_id=share_id, scope='hls', root=root, ver=ver, now=now
        )
        if token:
            out['hls_url'] = (
                f'{edge_base()}/p/{token}/'
                f'{quote("master.m3u8", safe="")}'
            )

    obj = mp4_object(source)
    if obj:
        token = issue_grant(
            share_id=share_id,
            scope='mp4',
            root=f'{private_key_prefix()}/',
            ver=ver,
            only=obj,
            now=now,
        )
        if token:
            # `only` is the full bucket-relative path; quote per segment.
            rel = '/'.join(quote(seg, safe='') for seg in obj.split('/'))
            out['mp4_url'] = f'{edge_base()}/p/{token}/{rel}'
    if not out['hls_url'] and not out['mp4_url']:
        return None
    return out


# ── Storage classification (private-first) ──────────────────────────────

def media_visibility_class(post, viewer_is_anonymous: bool = True) -> str:
    """Classify a post's media for storage routing. Mirrors
    `visible_posts_for(None)` — the anonymous-visibility primitive —
    because that is what determines whether bytes may sit on a public
    bucket.

    'public' iff the post would appear in an anonymous feed: visibility
    PUBLIC (the queryset applies no author/group narrowing for
    anonymous viewers). Everything else — AUTHENTICATED, FOLLOWERS,
    PRIVATE — is 'private'. Fail closed on missing attributes.
    """
    if getattr(post, 'visibility', '') != 'PUBLIC':
        return 'private'
    return 'public'
