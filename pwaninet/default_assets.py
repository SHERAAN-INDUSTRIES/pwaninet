"""VPERF-01 — bundled default image resolution shared by the React JSON APIs.

The optimized WebP derivatives and ``manifest.json`` live in the React app
(``public/assets/defaults/``); ``default_assets_data.py`` is a generated,
binary-free mirror produced by ``vasto-frontend/scripts/build-default-assets.py``
so Django can validate logical cover IDs, run the deterministic once-only
assignment and emit the same ``/assets/defaults/`` URLs without bundling
image data into Python or JavaScript.

Assignment contract (mirrored by ``src/lib/default-assets.ts``):

* Cover defaults are assigned **once** per user/group and persisted in the
  ``default_cover_id`` column. The first assignment is deterministic —
  ``fnv1a(f"{kind}:{pk}") % len(collection)`` — so every viewer, device and
  deploy resolves the same cover, and collection growth never reshuffles
  already-assigned rows.
* A valid custom ``cover_photo``/``group_pic`` always wins over defaults.
* Selecting a bundled cover stores only the logical ID; no image bytes are
  uploaded to R2.
"""
from __future__ import annotations

from django.contrib.staticfiles.storage import staticfiles_storage
from django.urls import reverse

from pwaninet.default_assets_data import DEFAULT_ASSETS
from users.storage import DEFAULT_AVATAR_NAME, DEFAULT_AVATAR_STATIC_NAME

DEFAULT_USER_AVATAR_URL = DEFAULT_ASSETS['avatars']['user']
DEFAULT_GROUP_AVATAR_URL = DEFAULT_ASSETS['avatars']['group']

# Legacy/static fallbacks for payloads shared with Django template surfaces
# where the React ``/assets/`` tree does not exist.
DEFAULT_COVER_STATIC_NAME = 'images/default_cover.jpg'
DEFAULT_GROUP_AVATAR_STATIC_NAME = 'images/default_group_avatar.jpg'

COVER_KINDS = ('profile-cover', 'group-cover')


def collection_ids(kind: str) -> list[str]:
    return list(DEFAULT_ASSETS['collections'].get(kind, ()))


def _fnv1a(text: str) -> int:
    """FNV-1a 32-bit — identical implementation in src/lib/default-assets.ts."""
    h = 0x811C9DC5
    for ch in text.encode('utf-8'):
        h ^= ch
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def default_cover_slot(kind: str, pk) -> str | None:
    """Deterministic collection slot for an entity — stable across deploys."""
    ids = collection_ids(kind)
    if not ids or pk is None:
        return None
    return ids[_fnv1a(f'{kind}:{pk}') % len(ids)]


def assign_cover_id(instance, kind: str) -> str | None:
    """Return the entity's persisted logical default cover ID, assigning once.

    Lazy, idempotent and race-safe: the write is a single conditional UPDATE
    so concurrent first reads cannot produce different assignments, and an
    existing valid stored ID is never rewritten (collection growth cannot
    reshuffle assignments).
    """
    ids = collection_ids(kind)
    if not ids:
        return None
    stored = getattr(instance, 'default_cover_id', None) or None
    if stored in ids:
        return stored
    chosen = default_cover_slot(kind, getattr(instance, 'pk', None))
    if chosen is None:
        return None
    if stored:
        # Stored ID no longer exists in the collection (asset retired):
        # repair it deterministically rather than silently changing renders.
        type(instance).objects.filter(pk=instance.pk).update(default_cover_id=chosen)
    else:
        from django.db.models import Q
        type(instance).objects.filter(pk=instance.pk).filter(
            Q(default_cover_id__isnull=True) | Q(default_cover_id=''),
        ).update(default_cover_id=chosen)
    instance.default_cover_id = chosen
    return chosen


def _media_version(name: str) -> str:
    """Content version for a stored file name — changes on every upload."""
    return format(_fnv1a(name) & 0xFFFFFFFF, '08x')


def media_version(name: str) -> str:
    """Public alias of :func:`_media_version` for media transport URLs."""
    return _media_version(name)


def _versioned_url(url_name: str, args: tuple, field_file) -> str | None:
    """Versioned authorized-transport URL for a stored image field."""
    name = (getattr(field_file, 'name', '') or '') if field_file is not None else ''
    if not name:
        return None
    try:
        url = reverse(url_name, args=args)
    except Exception:
        return None
    return f'{url}?v={_media_version(name)}'


def _largest_variant(variants: dict) -> str | None:
    if not variants:
        return None
    return variants[max(variants, key=lambda k: int(k))]


def resolve_cover(field_file, instance, kind: str, bundled_default=True):
    """Resolve a cover image field to ``{'url', 'default_id'}``.

    A valid custom image wins and is served through the versioned authorized
    transport (``field_file.url`` is unreliable: under hosted_dev it emits a
    CDN URL whose bucket prefix does not match where objects live, and it is
    never content-versioned). Otherwise the persisted/assigned bundled
    default is returned. ``default_id`` is None for custom covers.
    ``bundled_default=False`` emits the fingerprinted Django static default
    for payloads shared with legacy template surfaces.
    """
    if field_file is not None:
        name = getattr(field_file, 'name', '') or ''
        if name:
            if kind == 'profile-cover' and getattr(instance, 'pk', None):
                url = _versioned_url('posts:react_user_cover', (instance.pk,), field_file)
            elif kind == 'group-cover' and getattr(instance, 'pk', None):
                url = _versioned_url('groups:api_v1_group_media', (instance.pk, 'cover'), field_file)
            else:
                url = None
            if url is None:
                try:
                    url = field_file.url
                except Exception:
                    url = None
            if url:
                return {'url': url, 'default_id': None}
    default_id = None
    if instance is not None and getattr(instance, 'pk', None):
        default_id = assign_cover_id(instance, kind)
    if default_id is None:
        default_id = default_cover_slot(kind, getattr(instance, 'pk', None) if instance else None)
    if bundled_default:
        variants = DEFAULT_ASSETS['urls'].get(default_id) if default_id else None
        return {'url': _largest_variant(variants), 'default_id': default_id}
    return {
        'url': staticfiles_storage.url(DEFAULT_COVER_STATIC_NAME),
        'default_id': default_id,
    }


def resolve_group_avatar(group, bundled_default=True):
    """Resolve a group avatar to ``{'url', 'default_id'}``.

    Same contract as :func:`resolve_avatar`: a valid custom ``group_pic``
    uses the versioned authorized transport; otherwise the bundled silver
    group avatar (``bundled_default=False`` → fingerprinted static asset
    for legacy template surfaces).
    """
    pic = getattr(group, 'group_pic', None)
    name = (getattr(pic, 'name', '') or '') if pic is not None else ''
    if name:
        url = _versioned_url('groups:api_v1_group_media', (group.pk, 'photo'), pic)
        if url is None:
            try:
                url = pic.url
            except Exception:
                url = None
        if url:
            return {'url': url, 'default_id': None}
    if bundled_default:
        return {'url': DEFAULT_GROUP_AVATAR_URL, 'default_id': 'group-avatar-default'}
    return {
        'url': staticfiles_storage.url(DEFAULT_GROUP_AVATAR_STATIC_NAME),
        'default_id': 'group-avatar-default',
    }


def resolve_avatar(user, bundled_default=True):
    """Resolve a user avatar to ``{'url', 'default_id'}``.

    Custom avatars use the authorized, content-versioned transport endpoint
    (``?v=`` is a hash of the storage name, which changes on every upload).
    Accounts without a custom picture get the bundled silver default asset,
    which loads independently of object storage. ``bundled_default=False``
    returns the fingerprinted Django static URL instead — required for
    payloads also consumed by legacy Django surfaces where ``/assets/``
    does not exist.
    """
    pic = getattr(user, 'profile_pic', None)
    name = getattr(pic, 'name', '') or ''
    if not name or name == DEFAULT_AVATAR_NAME:
        url = (
            DEFAULT_USER_AVATAR_URL if bundled_default
            else default_avatar_static_url()
        )
        return {'url': url, 'default_id': 'avatar-default'}
    version = _media_version(name)
    return {
        'url': f"{reverse('posts:react_user_avatar', args=[user.pk])}?v={version}",
        'default_id': None,
    }


def default_avatar_static_url() -> str:
    """Fingerprinted Django static URL for the bundled silver avatar.

    Used where a same-origin static path is required (legacy templates and
    storage backends); the React asset URL is used by the JSON APIs.
    """
    return staticfiles_storage.url(DEFAULT_AVATAR_STATIC_NAME)
