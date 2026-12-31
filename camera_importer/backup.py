"""Local USB backup of the photo archive, run after successful imports.

The backup is a mirror: files removed from the archive are removed from the
drive too. The target drive is identified by its filesystem UUID
(`backup_uuid` in the config), so a differently-named or differently-shaped
USB stick is never backed up by mistake. When the configured drive is not
mounted, the backup is skipped and the import is unaffected.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def find_backup_mount(uuid: str) -> Path | None:
    """Return the mount point of the drive with this filesystem UUID, or None.

    Matches the UUID exactly; never falls back to name-based guessing, so an
    arbitrary USB drive can never be targeted by accident.
    """
    if not uuid:
        return None
    result = subprocess.run(
        ["findmnt", "-S", f"UUID={uuid}", "-o", "TARGET"],
        capture_output=True, text=True, check=False,
    )
    for target in result.stdout.splitlines():
        target = target.strip()
        if target and target != "TARGET":
            return Path(target)
    return None


def backup_archive(source: Path, mount: Path) -> dict:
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
