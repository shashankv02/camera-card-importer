"""Unit tests for the USB backup module."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from camera_importer.backup import backup_archive, find_backup_mount
from camera_importer.importer import Config


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "archive"
        (self.archive / "2024").mkdir(parents=True)
        (self.archive / "2024" / "photo.jpg").write_bytes(b"x" * 10)
        self.mount = self.root / "mount"
        self.mount.mkdir()

    def test_mirrors_archive_to_drive(self):
        result = backup_archive(self.archive, self.mount)
        self.assertEqual(result["state"], "complete")
        backed = self.mount / "CameraArchive"
        self.assertTrue((backed / "2024" / "photo.jpg").is_file())

    def test_delete_propagates_to_drive(self):
        backup_archive(self.archive, self.mount)
        (self.archive / "2024" / "photo.jpg").unlink()
        backup_archive(self.archive, self.mount)
        self.assertFalse((self.mount / "CameraArchive" / "2024" / "photo.jpg").exists())

    def test_reports_skipped_when_drive_full(self):
        with patch("shutil.disk_usage", return_value=type("U", (), {"free": 1})()):
            result = backup_archive(self.archive, self.mount)
        self.assertEqual(result["state"], "skipped")
        self.assertIn("free space", result["reason"])

    def test_find_backup_mount_matches_uuid_exactly(self):
        with patch("subprocess.run") as run:
            run.return_value.stdout = "/media/shashank/USB DISK\n"
            run.return_value.returncode = 0
            self.assertEqual(find_backup_mount("334A-063C"), Path("/media/shashank/USB DISK"))
            # The UUID is passed to findmnt as a source filter, not guessed.
            self.assertEqual(run.call_args.args[0][2], "UUID=334A-063C")

    def test_find_backup_mount_returns_none_when_absent(self):
        with patch("subprocess.run") as run:
            run.return_value.stdout = ""
            run.return_value.returncode = 0
            self.assertIsNone(find_backup_mount("334A-063C"))
        # An empty/absent UUID never triggers a lookup.
        with patch("subprocess.run") as run:
            self.assertIsNone(find_backup_mount(""))
            run.assert_not_called()

    def test_config_validates_backup_uuid(self):
        path = self.root / "config.json"
        path.write_text('{"card_uuid": "X", "destination": "/tmp/a", "backup_uuid": "  "}')
        with self.assertRaises(ValueError):
            Config.load(path)
        path.write_text('{"card_uuid": "X", "destination": "/tmp/a", "backup_uuid": "334A-063C"}')
        self.assertEqual(Config.load(path).backup_uuid, "334A-063C")
        path.write_text('{"card_uuid": "X", "destination": "/tmp/a"}')
        self.assertIsNone(Config.load(path).backup_uuid)


if __name__ == "__main__":
    unittest.main()
