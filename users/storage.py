"""Profile-picture storage with the bundled avatar served as a static asset."""

import logging

from django.core.files.storage import Storage, default_storage, storages
from django.contrib.staticfiles.storage import staticfiles_storage
from django.utils.deconstruct import deconstructible


logger = logging.getLogger(__name__)


DEFAULT_AVATAR_NAME = 'profile_pic/default_pic1.jpg'
# VPERF-01: static/images/default_pic1.jpg now contains the optimized silver
# default avatar from the React asset pipeline (Dev_assets source). The .jpg
# name is kept so stored names, MIME detection and legacy templates are
# unaffected.
DEFAULT_AVATAR_STATIC_NAME = 'images/default_pic1.jpg'


@deconstructible
class ProfilePictureStorage(Storage):
    """Delegate uploads to the configured media backend; keep the default in Git static assets."""

    def _is_default_avatar(self, name):
        return name == DEFAULT_AVATAR_NAME

    def _open(self, name, mode='rb'):
        if self._is_default_avatar(name):
            return staticfiles_storage.open(DEFAULT_AVATAR_STATIC_NAME, mode)
        return default_storage.open(name, mode)

    def _save(self, name, content):
        return default_storage.save(name, content)

    def _delete(self, name):
        if not self._is_default_avatar(name):
            default_storage.delete(name)

    def exists(self, name):
        if self._is_default_avatar(name):
            return True
        return default_storage.exists(name)

    def listdir(self, path):
        return default_storage.listdir(path)

    def size(self, name):
        if self._is_default_avatar(name):
            return staticfiles_storage.size(DEFAULT_AVATAR_STATIC_NAME)
        return default_storage.size(name)

    def url(self, name):
        if self._is_default_avatar(name):
            return staticfiles_storage.url(DEFAULT_AVATAR_STATIC_NAME)
        return default_storage.url(name)

    def path(self, name):
        if self._is_default_avatar(name):
            return staticfiles_storage.path(DEFAULT_AVATAR_STATIC_NAME)
        return default_storage.path(name)

    def __getattr__(self, name):
        return getattr(default_storage, name)


def get_hero_showcase_storage():
    """Return the public R2 storage used for curated hero imagery.

    Showcase artwork is public and must resolve through the CDN even when
    the default media backend is a local development filesystem (the hosted
    adapter). When no public hero storage is configured (for example local
    development without R2), fall back to the default storage.
    """
    try:
        return storages['hero_showcase']
    except Exception:
        logger.warning(
            "hero_showcase storage is not configured; falling back to default storage",
            exc_info=True,
        )
        return default_storage
