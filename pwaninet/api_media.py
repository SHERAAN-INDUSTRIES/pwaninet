"""Private, bounded media transport shared by authenticated development APIs."""
import asyncio
import hashlib
import mimetypes
import re
from django.conf import settings
from django.core.files.storage import storages
from django.http import HttpResponse, StreamingHttpResponse
from users.api_auth import _error


def _etag_for(name, size):
    """Strong validator derived from the storage object identity.

    Storage backends here never overwrite in place (``file_overwrite`` is
    False), so (name, size) changes exactly when the stored bytes change.
    """
    digest = hashlib.sha1(f'{name}:{size}'.encode('utf-8')).hexdigest()[:20]
    return f'"{digest}"'


def _etag_matches(header, etag):
    if not header:
        return False
    for candidate in header.split(','):
        candidate = candidate.strip()
        if candidate.startswith('W/'):
            candidate = candidate[2:].strip()
        if candidate == '*' or candidate == etag:
            return True
    return False


def _apply_media_headers(response, mime, cache_control, etag, length=None,
                         content_range=None):
    response['Content-Type'] = mime
    if length is not None:
        response['Content-Length'] = str(length)
    response['Accept-Ranges'] = 'bytes'
    response['Cache-Control'] = cache_control or 'private, no-store'
    response['Vary'] = 'Cookie'
    response['ETag'] = etag
    response['X-Content-Type-Options'] = 'nosniff'
    if content_range:
        response['Content-Range'] = content_range
    return response


def protected_file(request, field, mime=None, storage=None, cache_control=None,
                   allowed_mimes=None):
    if not field:
        return _error('not_found', 'Media is unavailable.', status=404)
    mime = mime or mimetypes.guess_type(field.name)[0] or ''
    allowed = allowed_mimes if allowed_mimes is not None else {
        'image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/avif',
        'video/mp4', 'video/webm', 'video/ogg',
        'application/vnd.apple.mpegurl', 'application/x-mpegurl', 'video/mp2t'}
    if mime not in allowed:
        return _error('not_found', 'Media is unavailable.', status=404)
    # VMS-04E-FINAL: callers may pin an explicit storage (e.g. the private
    # bucket for restricted posts); otherwise keep the legacy resolution.
    storage = storage or (
        storages[settings.HOME_MEDIA_READ_STORAGE]
        if getattr(settings, 'HOME_MEDIA_READ_STORAGE', None)
        else field.storage
    )
    try:
        size = storage.size(field.name)
    except Exception:
        return _error('not_found', 'Media is unavailable.', status=404)

    etag = _etag_for(field.name, size)
    # Conditional revalidation happens only after the caller's authorization
    # checks — every view resolves visibility before invoking this transport.
    if _etag_matches(request.headers.get('If-None-Match'), etag):
        response = HttpResponse(status=304)
        _apply_media_headers(response, mime, cache_control, etag)
        return response

    start, end = 0, size - 1
    value = request.headers.get('Range')
    if value:
        match = re.fullmatch(r'bytes=(\d*)-(\d*)', value)
        if not match or not any(match.groups()):
            match = None
        if match is None:
            response = HttpResponse(status=416)
            response['Content-Range'] = f'bytes */{size}'
            response['Cache-Control'] = 'private, no-store'
            return response
        left, right = match.groups()
        try:
            if left:
                start = int(left)
                end = min(int(right), end) if right else end
            else:
                start = max(0, size - int(right))
            if start > end or start >= size:
                raise ValueError
        except ValueError:
            response = HttpResponse(status=416)
            response['Content-Range'] = f'bytes */{size}'
            response['Cache-Control'] = 'private, no-store'
            return response

    try:
        reader = storage.open(field.name, 'rb')
        reader.seek(start)
    except Exception:
        return _error('not_found', 'Media is unavailable.', status=404)

    if request.method == 'HEAD':
        response = HttpResponse(status=206 if value else 200)
        return _apply_media_headers(
            response, mime, cache_control, etag,
            length=end - start + 1,
            content_range=f'bytes {start}-{end}/{size}' if value else None,
        )

    async def chunks():
        remaining = end - start + 1
        try:
            while remaining > 0:
                data = await asyncio.to_thread(reader.read, min(65536, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        finally:
            await asyncio.to_thread(reader.close)

    response = StreamingHttpResponse(chunks(), status=206 if value else 200)
    _apply_media_headers(
        response, mime, cache_control, etag,
        length=end - start + 1,
        content_range=f'bytes {start}-{end}/{size}' if value else None,
    )
    return response
