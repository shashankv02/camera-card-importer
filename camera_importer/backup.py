"""Local USB backup of the photo archive, run after successful imports.

The backup is a mirror: files removed from the archive are removed from the
drive too. It only runs when the drive is mounted, so an absent drive never
blocks or fails an import.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def find_backup_mount() -> Path | None:
    """Return the mount point of the backup USB drive, or None if absent."""
    result = subprocess.run(
        ["findmnt", "-tn", "vfat,exfat,ntfs", "-o", "TARGET"],
        capture_output=True, text=True, check=False,
    )
    for target in result.stdout.splitlines():
        target = target.strip()
        if not target:
            continue
        path = Path(target)
        # Ignore the system's own vfat mounts (e.g. /boot/efi).
        if path.name.upper().startswith(("USB", "BACKUP", "ARCHIVE")):
            return path
    return None


def backup_archive(source: Path, mount: Path, log=None) -> dict:
    """Mirror `source` into `mount/CameraArchive`. Returns a result dict.

    Never raises for an absent drive — the caller treats that as 'skipped'.
    """
    destination = mount / "CameraArchive"
    source = Path(source).resolve()
    if not source.is_dir():
        raise ValueError(f"Archive is not a directory: {source}")
    free = shutil.disk_usage(mount).free
    used = sum(f.stat().st_size for f in source.rglob("*") if f.is_file())
    if used > free * 0.9:
        return {"state": "skipped", "reason": "not enough free space on the drive"}
    destination.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["rsync", "-a", "--delete", f"{source}/", f"{destination}/"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return {"state": "error", "reason": result.stderr.strip()[:200]}
    return {"state": "complete", "destination": str(destination)}