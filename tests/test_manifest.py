"""Unit tests for the import manifest (skip already-imported source files)."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from camera_importer import cli
from camera_importer.importer import Config
from camera_importer.manifest import ImportManifest


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'staging'
        self.source.mkdir()
        self.config = Config('TEST', self.root / 'archive',
                             source_path=str(self.source),
                             remove_originals=False, reserve_bytes=0,
                             track_imports=True)

    def photo(self, name='DSC0001.JPG', date='2024:02:03 12:34:56'):
        path = self.source / name
        exif = Image.Exif()
        exif[34665] = {36867: date}
        Image.new('RGB', (3, 3), 'red').save(path, exif=exif)
        return path

    def run_import(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.import_card(self.config, True)

    def test_second_run_skips_already_imported(self):
        path = self.photo()
        self.assertEqual(self.run_import(), 0)
        self.assertTrue((self.config.destination / '2024/2024-02-03/DSC0001.JPG').exists())
        # The manifest recorded the source file.
        from camera_importer.progress import status_path
        manifest = ImportManifest(status_path(self.config).parent / 'import-manifest.sqlite3')
        self.assertEqual(manifest.count(), 1)
        # Second run: the source is unchanged, so the manifest skips it. The
        # import still reports success but processes nothing new.
        self.assertEqual(self.run_import(), 0)
        self.assertEqual(manifest.count(), 1)

    def test_changed_source_is_reimported(self):
        path = self.photo()
        self.assertEqual(self.run_import(), 0)
        # Modify the source: size/mtime change, so the manifest must re-import.
        path.write_bytes(path.read_bytes() + b'\x00' * 100)
        self.assertEqual(self.run_import(), 0)

    def test_track_imports_default_off(self):
        config = Config('TEST', self.root / 'archive',
                        source_path=str(self.source), reserve_bytes=0)
        self.assertFalse(config.track_imports)

    def test_manifest_forget_missing(self):
        manifest = ImportManifest(self.root / 'state/import-manifest.sqlite3')
        path = self.photo()
        manifest.record(path, 10, 123, 'abc', '/dest')
        self.assertEqual(manifest.count(), 1)
        path.unlink()
        self.assertEqual(manifest.forget_missing(self.source), 1)
        self.assertEqual(manifest.count(), 0)


if __name__ == '__main__':
    unittest.main()