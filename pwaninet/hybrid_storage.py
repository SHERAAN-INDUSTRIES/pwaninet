"""Read-only fallback storage for the hosted development media adapter.

The development environment has media split across two backends: objects
uploaded while USE_S3 was enabled live in the configured S3-compatible
bucket, while older/local uploads remain on the filesystem under MEDIA_ROOT.
This storage tries each backend in order and delegates to the first that
has the object, so authorized media reads work regardless of where the
file was originally written.
"""
from django.conf import settings
from django.core.files.storage import Storage, storages


class FallbackMediaStorage(Storage):
    """Delegates every operation to the first backend that has the name."""

    def _backends(self):
        names = getattr(
            settings,
            'HOME_MEDIA_FALLBACK_STORAGES',
            ('home_media_s3', 'home_media_disk'),
        )
        return [storages[name] for name in names]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # VPERF-D6: media object names are content-unique; the winning
        # backend is stable, so cache the resolution instead of repeating
        # exists() probes on every size()/open() (protected_file resolves
        # twice per response).
        self._resolved = {}

    def _resolve(self, name):
        cached = self._resolved.get(name)
        if cached is not None:
            return cached
        backends = self._backends()
        for backend in backends:
            try:
                if backend.exists(name):
                    if len(self._resolved) < 4096:
                        self._resolved[name] = backend
                    return backend
            except Exception:
                continue
        return backends[0]

    # Read-side delegation used by protected_file and friends.
    def size(self, name):
        return self._resolve(name).size(name)

    def open(self, name, mode='rb'):
        return self._resolve(name).open(name, mode)

    def exists(self, name):
        return any(
            backend.exists(name)
            for backend in self._backends()
        )

    def url(self, name):
        return self._resolve(name).url(name)

    def path(self, name):
        return self._resolve(name).path(name)

    def get_modified_time(self, name):
        return self._resolve(name).get_modified_time(name)

    def get_accessed_time(self, name):
        return self._resolve(name).get_accessed_time(name)

    def get_created_time(self, name):
        return self._resolve(name).get_created_time(name)

    def delete(self, name):
        raise NotImplementedError('FallbackMediaStorage is read-only.')

    def save(self, name, content, max_length=None):
        raise NotImplementedError('FallbackMediaStorage is read-only.')
