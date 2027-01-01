"""Configuration, metadata and durable photo transfers."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:
    HEIF_AVAILABLE = False

SUPPORTED = {".jpg", ".jpeg", ".arw", ".tif", ".tiff", ".heic", ".heif", ".png"}


@dataclass(frozen=True)
class Config:
    card_uuid: str
    destination: Path
    source_subdirectory: str = "DCIM"
    extensions: tuple[str, ...] = (".jpg", ".jpeg", ".arw")
    remove_originals: bool = False
    reserve_bytes: int = 1024**3
    source_path: str | None = None
    backup_uuid: str | None = None
    track_imports: bool = False

    @classmethod
    def load(cls, path: Path) -> Config:
        data = json.loads(path.read_text())
        allowed = set(cls.__dataclass_fields__)
        if not isinstance(data, dict) or set(data) - allowed:
            raise ValueError("Config must be an object with only documented keys")
        if not isinstance(data.get("card_uuid"), str) or not data["card_uuid"].strip():
            raise ValueError("card_uuid is required")
        raw_dest = data.get("destination")
        if not isinstance(raw_dest, str) or not raw_dest:
            raise ValueError("destination is required")
        destination = Path(raw_dest).expanduser()
        if not destination.is_absolute():
            raise ValueError("destination must be absolute or begin with ~/")
        subdir = data.get("source_subdirectory", "DCIM")
        if (not isinstance(subdir, str) or not subdir or Path(subdir).is_absolute()
                or ".." in Path(subdir).parts or subdir == "."):
            raise ValueError("source_subdirectory must be a relative directory without ..")
        source_path = data.get("source_path")
        if source_path is not None:
            if not isinstance(source_path, str) or not source_path.strip():
                raise ValueError("source_path must be a non-empty string or absent")
            source_path = str(Path(source_path).expanduser())
        extensions = data.get("extensions", [".jpg", ".jpeg", ".arw"])
        if not isinstance(extensions, list) or not extensions or any(
            not isinstance(e, str) or e.lower() not in SUPPORTED for e in extensions
        ):
            raise ValueError(f"extensions must be a nonempty list from {sorted(SUPPORTED)}")
        remove = data.get("remove_originals", False)
        if type(remove) is not bool:
            raise ValueError("remove_originals must be true or false")
        reserve = data.get("reserve_bytes", 1024**3)
        if type(reserve) is not int or reserve < 0:
            raise ValueError("reserve_bytes must be a nonnegative integer")
        backup_uuid = data.get("backup_uuid")
        if backup_uuid is not None:
            if not isinstance(backup_uuid, str) or not backup_uuid.strip():
                raise ValueError("backup_uuid must be a non-empty string or absent")
            backup_uuid = backup_uuid.strip()
        track = data.get("track_imports", False)
        if type(track) is not bool:
            raise ValueError("track_imports must be a boolean")
        return cls(data["card_uuid"].strip(), destination, subdir,
                   tuple(e.lower() for e in extensions), remove, reserve, source_path,
                   backup_uuid, track)


def find_card(uuid: str) -> Path | None:
    result = subprocess.run(
        ["lsblk", "--json", "--output", "UUID,MOUNTPOINTS"],
        check=True, text=True, capture_output=True,
    )
    data = json.loads(result.stdout)
    matches: set[Path] = set()

    def visit(nodes):
        for node in nodes:
            if (node.get("uuid") or "").casefold() == uuid.casefold():
                matches.update(Path(m) for m in node.get("mountpoints", []) if m)
            visit(node.get("children", []))

    visit(data["blockdevices"])
    if len(matches) > 1:
        raise ValueError("Multiple mounts match card_uuid; refusing an ambiguous source")
    return next(iter(matches), None)


def source_directory(card: Path, config: Config) -> Path:
    if config.source_path:
        # Folder-source mode: import from an explicit directory (e.g. an iPhone
        # staging share) instead of scanning for a card by UUID.
        source = Path(config.source_path).expanduser()
        if not source.is_absolute():
            raise ValueError("source_path must be absolute or begin with ~/")
        source = source.resolve()
        destination = config.destination.resolve()
        if destination.is_relative_to(source) or source.is_relative_to(destination):
            raise ValueError("Source and destination directories must not overlap")
        if not source.is_dir():
            raise ValueError(f"Source directory does not exist: {source}")
        return source
    card = card.resolve(strict=True)
    source = card / config.source_subdirectory
    # Do not follow a substituted camera folder or import back into the card.
    current = card
    for component in Path(config.source_subdirectory).parts:
        current /= component
        if current.is_symlink():
            raise ValueError("Source directory must not contain symbolic links")
    destination = config.destination.resolve()
    if destination.is_relative_to(card) or card.is_relative_to(destination):
        raise ValueError("Card and destination directories must not overlap")
    if not source.is_dir():
        raise ValueError(f"Camera directory does not exist: {source}")
    return source


def photos(source: Path, extensions: tuple[str, ...]):
    # os.walk does not descend into symlink directories; hidden directories are excluded.
    for directory, dirs, names in os.walk(source, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                         and not (Path(directory) / d).is_symlink())
        for name in sorted(names):
            path = Path(directory) / name
            if not name.startswith(".") and path.suffix.lower() in extensions:
                if stat.S_ISREG(path.lstat().st_mode):
                    yield path


def capture_date(path: Path) -> dt.date:
    if path.suffix.lower() in {".arw", ".tif", ".tiff"}:
        with path.open("rb") as stream:
            exif = Image.Exif()
            exif.load_from_fp(stream)
            value = exif.get_ifd(34665).get(36867)
    else:
        with Image.open(path) as image:
            value = image.getexif().get_ifd(34665).get(36867)
    if not value:
        raise ValueError("No EXIF DateTimeOriginal; left on card")
    return dt.datetime.strptime(value, "%Y:%m:%d %H:%M:%S").date()


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sync_directory(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_directory(path: Path):
    """Create directories and persist each new directory entry."""
    if path.is_symlink():
        raise ValueError(f"Refusing symbolic-link destination: {path}")
    if path != path.parent:
        durable_directory(path.parent)
    if not path.exists():
        path.mkdir(exist_ok=True)
        sync_directory(path.parent)
    if not path.is_dir():
        raise ValueError(f"Not a directory: {path}")


def record(destination: Path, event: dict):
    path = destination / "import-log.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as stream:
        stream.write(json.dumps({"time": dt.datetime.now(dt.timezone.utc).isoformat(),
                                 **event}) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(destination)


def signature(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Not a regular file: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def same_file(path: Path, expected: str) -> bool:
    if path.is_symlink():
        raise ValueError(f"Refusing symbolic-link file: {path}")
    if not path.exists():
        return False
    signature(path)
    return digest(path) == expected


def transfer(source: Path, day: dt.date, config: Config, progress=None) -> Path:
    progress = progress or (lambda phase: None)
    destination = config.destination.resolve()
    folder = destination / str(day.year) / day.isoformat()
    durable_directory(folder)
    before = signature(source)
    progress('Checking original')
    source_hash = digest(source)
    target = folder / source.name
    if target.exists() or target.is_symlink():
        if not same_file(target, source_hash):
            target = folder / f"{source.stem}__{source_hash}{source.suffix}"
    if target.exists() or target.is_symlink():
        if not same_file(target, source_hash):
            raise RuntimeError(f"Conflicting hash-suffixed destination: {target}")
    else:
        if shutil.disk_usage(destination).free < before[2] + config.reserve_bytes:
            raise RuntimeError("Insufficient free space including configured reserve")
        progress('Copying photo')
        fd, name = tempfile.mkstemp(prefix=".import-", dir=folder)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output, 4 * 1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            progress('Verifying copy')
            if digest(temporary) != source_hash:
                raise RuntimeError("Copy verification failed; original retained")
            shutil.copystat(source, temporary)
            with temporary.open("rb") as stream:
                os.fsync(stream.fileno())
            # Atomic publication with no overwrite, even if another writer races us.
            os.link(temporary, target)
            sync_directory(folder)
        finally:
            temporary.unlink(missing_ok=True)
    progress('Verifying saved photo')
    if not same_file(target, source_hash):
        raise RuntimeError("Destination verification failed; original retained")
    # Also flush reused destinations before allowing source deletion.
    with target.open("rb") as stream:
        os.fsync(stream.fileno())
    sync_directory(folder)
    if signature(source) != before or digest(source) != source_hash or signature(source) != before:
        raise RuntimeError("Source changed during import; original retained")
    record(destination, {"action": "verified", "source": str(source),
                         "destination": str(target), "sha256": source_hash})
    if config.remove_originals and not _is_no_auto_delete(source, config.source_path):
        progress('Removing verified original')
        source.unlink()
        sync_directory(source.parent)
        record(destination, {"action": "removed-original", "source": str(source),
                             "destination": str(target)})
    return target


def _is_no_auto_delete(source: Path, source_path: str | None) -> bool:
    """True when the source lives under a 'no_auto_delete' folder in the source tree.

    Lets a staging folder (e.g. an rsync mirror of someone else's photos) be
    imported without the importer deleting the originals, so the mirror stays
    intact for incremental re-pulls.
    """
    if not source_path:
        return False
    try:
        root = Path(source_path).resolve()
        source = Path(source).resolve()
    except OSError:
        return False
    if not source.is_relative_to(root):
        return False
    return any(part == "no_auto_delete" for part in source.relative_to(root).parts)
