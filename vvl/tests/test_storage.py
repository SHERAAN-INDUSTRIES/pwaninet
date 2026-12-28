"""Storage backend regression tests."""

import os
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from vvl import storage


class LocalVvlStorageRootTest(SimpleTestCase):
    """VVL_STORAGE_ROOT='' must not resolve to the process cwd — that
    leaked ``vvl/<doc>/<ver>/…`` artifact trees into the repo."""

    def setUp(self):
        storage.reset_storage_cache()
        self._tmp = tempfile.TemporaryDirectory(prefix='vvl-storage-')
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(storage.reset_storage_cache)

    def test_empty_storage_root_falls_back_to_media_root(self):
        with override_settings(MEDIA_ROOT=self._tmp.name,
                               VVL_STORAGE_ROOT=''):
            backend = storage.LocalVvlStorage()
            expected = Path(self._tmp.name) / 'vvl-private'
            self.assertEqual(backend.root, expected)
            self.assertFalse(str(backend.root).startswith(os.getcwd()))

    def test_unset_storage_root_uses_media_root(self):
        with override_settings(MEDIA_ROOT=self._tmp.name):
            # simulate the attribute being absent entirely
            from django.conf import settings
            del settings.VVL_STORAGE_ROOT
            try:
                backend = storage.LocalVvlStorage()
            finally:
                settings.VVL_STORAGE_ROOT = ''
            self.assertEqual(backend.root,
                             Path(self._tmp.name) / 'vvl-private')

    def test_explicit_storage_root_wins(self):
        custom = os.path.join(self._tmp.name, 'custom-root')
        with override_settings(VVL_STORAGE_ROOT=custom):
            backend = storage.LocalVvlStorage()
            self.assertEqual(backend.root, Path(custom))
