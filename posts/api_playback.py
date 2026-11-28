"""VMS-04C — authenticated playback authorization endpoint.

POST /api/v1/social/posts/<share_id>/playback/

Returns short-lived signed edge-playback descriptors. Authorization is
enforced by `visible_posts_for` — the same primitive as every other
media surface; unauthorized requests get a uniform 404 and never a
usable URL. The Django media proxy remains the fallback whenever edge
delivery is unconfigured or fails.
"""
import logging

from django.conf import settings
from django.views.decorators.http import require_http_methods

from pwaninet.api_bootstrap import _auth_gate
from users.api_auth import _error, _json, _fixed_window_limited
from users.services.privacy import visible_posts_for
from posts.api_home import _source
from posts.media_grants import (
    edge_readiness, grants_configured, hls_root, mp4_object,
    playback_urls,
)

logger = logging.getLogger('posts.api_playback')

# Grant issuance is cheap but must not be abusable for oracle probing.
_RATE_LIMIT = 30
_RATE_WINDOW = 300


@require_http_methods(['POST'])
def playback(request, share_id):
    denied = _auth_gate(request)
    if denied is not None:
        return denied
    if _fixed_window_limited(request, 'mediapb', _RATE_LIMIT, _RATE_WINDOW):
        response = _error(
            'rate_limited',
            'Too many playback requests. Please wait a few minutes.',
            status=429,
        )
        response['Retry-After'] = str(_RATE_WINDOW)
        return response

    # Uniform 404 for anything the viewer cannot see — no enumeration.
    post = visible_posts_for(request.user).filter(share_id=share_id).first()
    if post is None:
        return _error('not_found', 'Media is unavailable.', status=404)
    source = _source(request.user, post)
    if source is None:
        return _error('not_found', 'Media is unavailable.', status=404)

    if not grants_configured():
        # Edge delivery not configured in this environment — the client
        # falls back to the authorized Django proxy. Not an error state.
        return _error('unavailable', 'Edge playback is not configured.', status=503)

    # VMS-04E — typed readiness semantics for AUTHORIZED posts only.
    # Unauthorized viewers never reach this point (uniform 404 above), so
    # these codes disclose nothing about posts they cannot see.
    vstatus = getattr(source, 'video_status', '') or ''
    if vstatus in ('pending', 'transcoding'):
        return _error(
            'media_processing',
            'Media is still being processed.',
            status=409,
        )
    if vstatus == 'failed':
        return _error(
            'media_invalid',
            'Media processing failed.',
            status=404,
        )
    # No playable asset at all → invalid media, distinct from "edge
    # tree not yet published".
    if not (hls_root(source) or mp4_object(source)):
        return _error('media_invalid', 'Media is unavailable.', status=404)
    readiness = edge_readiness(source)
    if readiness == 'absent':
        return _error(
            'edge_unavailable',
            'Edge media is not yet available.',
            status=503,
        )
    if readiness == 'unknown':
        return _error(
            'edge_infrastructure',
            'Media storage is temporarily unavailable.',
            status=503,
        )

    urls = playback_urls(source, str(share_id))
    if urls is None:
        return _error('media_invalid', 'Media is unavailable.', status=404)

    response = _json({
        'version': 1,
        'account_id': str(request.user.pk),
        'share_id': str(share_id),
        'scope': 'media',
        'hls_url': urls['hls_url'],
        'mp4_url': urls['mp4_url'],
        'media_version': urls.get('media_version'),
        'expires_at': urls['expires_at'],
    })
    response['Cache-Control'] = 'private, no-store'
    return response
