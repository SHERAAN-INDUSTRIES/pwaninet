"""VMS-04E-FINAL — visibility-aware media storage routing.

Restricted posts (anything `media_visibility_class` does not call
'public') must keep source uploads and all derived media inside the
private bucket for their entire lifecycle. This module is the single
place that decides which storage backend a post-media write lands in and
which backend an authorized read should consult.

Write routing is per-field-instance: Django's ``FieldFile`` copies
``field.storage`` into an instance attribute at wrap time, so assigning
``file.storage`` before ``file.save()`` redirects that one object without
mutating the shared model field. For models whose ``save()`` generates
additional files internally (``PostImage`` thumbnails), use
``private_field_storage`` to swap the field storage for the duration of
the save — Celery workers are prefork and handle one task per process,
so the swap cannot leak across requests.
"""
from contextlib import contextmanager

from django.conf import settings
from django.core.files.storage import default_storage, storages


def private_media_storage():
    """The VMS-04C private bucket backend, or None when unconfigured."""
    if not getattr(settings, 'PRIVATE_MEDIA_BUCKET', ''):
        return None
    try:
        return storages['private_media']
    except Exception:
        return None


def post_is_private(post) -> bool:
    """True when the post's media must not sit on a public bucket."""
    if post is None:
        return False
    try:
        from posts.media_grants import media_visibility_class
        return media_visibility_class(post) == 'private'
    except Exception:
        # Fail closed: an unclassifiable post is treated as restricted.
        return True


def private_write_storage(post):
    """Storage backend for new writes of this post's media.

    Returns the private backend for restricted posts when configured,
    else None — the caller then keeps the field's default storage
    (local/dev environments without R2 have no public bucket to leak
    into anyway).
    """
    if not post_is_private(post):
        return None
    return private_media_storage()


def save_post_file(instance, field_name, filename, content, storage=None):
    """``field.save()`` optionally routed to an explicit storage backend."""
    file = getattr(instance, field_name)
    if storage is not None:
        file.storage = storage
    file.save(filename, content, save=True)


@contextmanager
def private_field_storage(model, field_names, enabled=True):
    """Point ``model``'s file fields at private_media storage in-scope.

    Needed for ``PostImage.save()``, which assigns thumbnail FieldFiles
    internally — per-instance ``.storage`` overrides cannot reach them.
    Restores the original storages on exit.
    """
    storage = private_media_storage() if enabled else None
    if storage is None:
        yield
        return
    fields = [model._meta.get_field(name) for name in field_names]
    previous = [f.storage for f in fields]
    for field in fields:
        field.storage = storage
    try:
        yield
    finally:
        for field, prev in zip(fields, previous):
            field.storage = prev


class _ChainStorage:
    """Read-only storage that resolves each name against backends in
    order — private bucket first, then the field's legacy storage. Only
    the two read operations ``protected_file`` uses are implemented."""

    def __init__(self, backends):
        self._backends = [b for b in backends if b is not None]
        # VPERF-D6: object names are content-unique, so the winning backend
        # for a name is stable. Remembering it avoids repeating exists()
        # HEAD/stat probes on every size()/open() call within a request
        # (protected_file resolves twice per response).
        self._resolved = {}

    def _resolve(self, name):
        cached = self._resolved.get(name)
        if cached is not None:
            return cached
        for backend in self._backends:
            try:
                if backend.exists(name):
                    if len(self._resolved) < 4096:
                        self._resolved[name] = backend
                    return backend
            except Exception:
                continue
        return self._backends[0]

    def exists(self, name):
        return any(
            backend.exists(name)
            for backend in self._backends
        )

    def size(self, name):
        return self._resolve(name).size(name)

    def open(self, name, mode='rb'):
        return self._resolve(name).open(name, mode)


def read_storage_for(source, field=None):
    """Authorized read storage for a visible post's media.

    Restricted posts resolve against the private bucket FIRST, then the
    field's legacy storage (local disk spool, public bucket copies from
    the migration window) — private-first objects stay reachable without
    any public copy existing. Public posts keep the legacy read path:
    ``HOME_MEDIA_READ_STORAGE`` hybrid reader when configured, else the
    field's own storage.
    """
    private = private_media_storage() if (
        source is not None and post_is_private(source)
    ) else None
    if getattr(settings, 'HOME_MEDIA_READ_STORAGE', None):
        legacy = storages[settings.HOME_MEDIA_READ_STORAGE]
    else:
        legacy = getattr(field, 'storage', None) or default_storage
    if private is not None:
        return _ChainStorage([private, legacy])
    return legacy
