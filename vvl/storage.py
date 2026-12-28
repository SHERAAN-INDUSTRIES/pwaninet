"""VVL-owned storage abstraction (ADR-009).

Parallel to — never importing — the legacy ``documents`` storage stack.
Backends are selected by ``settings.VVL_STORAGE_BACKEND``:

- ``local``   — private filesystem tree under ``settings.VVL_STORAGE_ROOT``
- ``private`` — Django private storage (signed-URL capable, production)

Keys are always namespaced ``vvl/<document_id>/<version_id>/<kind>/<name>``.
"""

import hashlib
import os
from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage


def storage_key(document_id: int, version_id: int, kind: str, name: str) -> str:
    safe = ''.join(c for c in name if c.isalnum() or c in '._-') or 'blob'
    return f'vvl/{document_id}/{version_id}/{kind}/{safe}'


def checksum_fileobj(fileobj: BinaryIO, chunk_size: int = 1024 * 1024) -> tuple[str, int]:
    """Return ('sha256:<hex>', size_bytes) while streaming."""
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = fileobj.read(chunk_size)
        if not chunk:
            break
        digest.update(chunk)
        size += len(chunk)
    fileobj.seek(0)
    return 'sha256:' + digest.hexdigest(), size


@runtime_checkable
class VvlStorageBackend(Protocol):
    def save(self, key: str, fileobj: BinaryIO, content_type: str = '') -> str: ...
    def open(self, key: str) -> BinaryIO: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def size(self, key: str) -> int: ...


class LocalVvlStorage:
    """Private filesystem backend — no public URL exposure, ever."""

    def __init__(self, root=None):
        # VVL_STORAGE_ROOT='' (env default) must fall back to MEDIA_ROOT —
        # Path('') resolves to the process cwd and leaks storage into
        # the repo tree.
        configured = root or getattr(settings, 'VVL_STORAGE_ROOT', '') \
            or (Path(settings.MEDIA_ROOT) / 'vvl-private')
        self.root = Path(configured)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # prevent traversal
        rel = Path(key)
        if rel.is_absolute() or '..' in rel.parts:
            raise ValueError(f'invalid storage key: {key}')
        return self.root / rel

    def save(self, key: str, fileobj: BinaryIO, content_type: str = '') -> str:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('wb') as out:
            for chunk in iter(lambda: fileobj.read(1024 * 1024), b''):
                out.write(chunk)
        return key

    def open(self, key: str) -> BinaryIO:
        return self._path(key).open('rb')

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def size(self, key: str) -> int:
        return self._path(key).stat().st_size


class DjangoStorageVvlBackend:
    """Backend over a Django Storage instance (private storage in prod)."""

    def __init__(self, storage: Storage = None):
        if storage is None:
            from django.core.files.storage import default_storage
            storage = default_storage
        self.storage = storage

    def save(self, key: str, fileobj: BinaryIO, content_type: str = '') -> str:
        if self.storage.exists(key):
            self.storage.delete(key)
        return self.storage.save(key, ContentFile(fileobj.read()))

    def open(self, key: str) -> BinaryIO:
        return self.storage.open(key, 'rb')

    def exists(self, key: str) -> bool:
        return self.storage.exists(key)

    def delete(self, key: str) -> None:
        self.storage.delete(key)

    def size(self, key: str) -> int:
        return self.storage.size(key)


_backend = None


def get_storage() -> VvlStorageBackend:
    global _backend
    if _backend is None:
        kind = getattr(settings, 'VVL_STORAGE_BACKEND', 'local')
        _backend = (DjangoStorageVvlBackend()
                    if kind == 'django' else LocalVvlStorage())
    return _backend


def reset_storage_cache():
    """Test hook."""
    global _backend
    _backend = None
