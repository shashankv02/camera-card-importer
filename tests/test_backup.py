"""Unit tests for the USB backup module."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from camera_importer.backup import backup_archive, find_backup_mount


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "archive"
        (self.archive / "2024").mkdir(parents=True)
        (self.archive / "2024 / photo.jpg".replace(" ", "")).write_bytes(b"x" * 10)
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
        # shutil.disk_usage reports the real filesystem; simulate a full drive
        # by patching it to return almost no free space.
        with patch("shutil.disk_usage", return_value=type("U", (), {"free": 1})()):
            result = backup_archive(self.archive, self.mount)
        self.assertEqual(result["state"], "skipped")
        self.assertIn("free space", result["reason"])

    def test_find_backup_mount_ignores_system_mounts(self):
        # No USB-like mount present -> None, never crashes.
        with patch("subprocess.run") as run:
            run.return_value.stdout = "/boot/efi\n/media/shashank/USB DISK\n"
            run.return_value.returncode = 0
            self.assertEqual(find_backup_mount(), Path("/media/shashank/USB DISK"))
        with patch("subprocess.run") as run:
            run.return_value.stdout = "/boot/efi\n"
            run.return_value.returncode = 0
            self.assertIsNone(find_backup_mount())


if __name__ == "__main__":
    unittest.main()