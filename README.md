# Camera Card Importer

A small Linux utility that imports camera photos into capture-date folders, verifies every transfer, and can run automatically when a known SD card is mounted.

```text
CameraArchive/
└── 2024/
    ├── 2024-02-03/
    │   ├── DSC0001.ARW
    │   └── DSC0001.JPG
    └── 2024-02-04/
        └── DSC0002.JPG
```

- Configurable card UUID, archive directory, file extensions, and free-space reserve.
- Read-only preview by default. Copying requires `--execute`; deletion also requires `remove_originals: true` in the configuration.
- SHA-256 verification, durable writes, an audit log, and resumable imports.
- Existing identical files are reused. Different files with the same name receive a content-hash suffix, never an overwrite.
- Optional systemd user timer checks for the configured card every 30 seconds.

## Requirements

Linux, Python 3.10+, Pillow 10.2+, and `lsblk` (from util-linux). Automatic operation additionally needs a systemd user session. The destination must be a local filesystem supporting hard links and directory `fsync`, such as ext4. Network filesystems and Windows/macOS are not supported.

JPEG, Sony ARW, and TIFF metadata are supported. The default extensions are JPEG and ARW. Other RAW formats, video, and sidecars are not imported. The camera's EXIF `DateTimeOriginal` determines the date; no timezone conversion or filesystem-date fallback is applied. Files without readable capture dates stay on the card for review.

## Install

From a checkout of this repository:

```bash
python3 -m venv ~/.local/share/camera-card-importer/venv
~/.local/share/camera-card-importer/venv/bin/python -m pip install .
```

On Ubuntu, if `venv` is unavailable, install `python3-venv` first. Keep the virtual environment at this path: the automatic service records its Python executable. The repository checkout is not needed at runtime after installation.

## Configure your card

Find the filesystem UUID of the mounted SD-card **partition**:

```bash
lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINTS
```

Create your local configuration:

```bash
mkdir -p ~/.config/camera-card-importer
cp config.example.json ~/.config/camera-card-importer/config.json
```

Edit that file and replace `REPLACE-WITH-YOUR-CARD-UUID`. Set `destination` to an absolute path or a path beginning with `~/`.

```json
{
  "card_uuid": "REPLACE-WITH-YOUR-CARD-UUID",
  "destination": "~/Pictures/CameraArchive",
  "source_subdirectory": "DCIM",
  "extensions": [".jpg", ".jpeg", ".arw"],
  "remove_originals": false,
  "reserve_bytes": 1073741824
}
```

Keep `remove_originals` false to retain the card's photos. Set it to true for a verified move: the original is deleted only after the destination is flushed to disk, both copies are checked, and verification is logged. There is no additional interactive prompt during an automatic import.

`reserve_bytes` preserves 1 GiB of available archive space by default. Hidden files and directories, symbolic links, and files outside the configured source subdirectory are ignored. The card and archive directories must not overlap.

## Preview and run

Preview is read-only and does not create the archive:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer run
```

Perform the import using your configuration:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer run --execute
```

An alternative configuration can be selected with `--config /absolute/path/to/config.json`. Each configuration selects one card; multiple configurations can be run manually. The built-in service installer manages one timer/configuration per user, and a later installation replaces those unit settings.

Exit codes: `0` for success, absent/unmounted card, or another import already running; `1` for a configuration or transfer error; `2` if files were skipped for unreadable capture dates.

## Automatically import on connection

After reviewing a preview, install and enable the user timer:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer install-service --enable
```

Insert the card while logged into your Linux desktop. Once the desktop mounts it, the importer starts on the next check (about 30 seconds). If needed, open Files and select the card to mount it. The importer does not mount cards itself. It matches the filesystem UUID, not a changeable `/dev/sdX` name. Reformatting a card may change its UUID and require updating your configuration.

Use `--interval 60` to check every minute. Omitting `--enable` writes the units and reloads systemd without explicitly starting the timer; it does not disable a timer that was already enabled.

Start an import immediately:

```bash
systemctl --user start --no-block camera-card-importer.service
```

Watch progress:

```bash
journalctl --user -u camera-card-importer.service -n 20 -f
```

Ctrl+C stops viewing the log, not the import. A `Complete:` line summarizes a completed pass. `activating (start)` in `systemctl --user status camera-card-importer.service` means an import is running; `inactive (dead)` is normal after success. Later empty passes may print zero photos. When originals are retained, each pass re-verifies matching files, which can be expensive for a large card; disable the timer or eject the card after completion.

Pause automatic imports and stop the current run:

```bash
systemctl --user disable --now camera-card-importer.timer
systemctl --user stop camera-card-importer.service
```

Resume:

```bash
systemctl --user enable --now camera-card-importer.timer
```

Wait for the import to finish, then eject the card through Files before physically removing it. A user timer is a polling routine, not a hardware event hook; it requires an active user service manager and an already mounted card.

## Repeat runs and failure behavior

A lock prevents overlapping imports into the same archive. Completed files are published atomically using a hard link from a temporary file. The importer verifies the destination and rechecks the source before deleting anything. If interrupted after copying but before deletion, the next run verifies and reuses that destination. Different-content filename collisions use a full SHA-256 suffix. Duplicates are recognized at their expected date/name path, not globally across renamed or reorganized files.

Copy, disk-space, or verification errors stop that pass. Automatic checks retry later. Missing metadata is logged and left on the card. Unexpected power loss can leave hidden `.import-*` temporary files: they are not counted as imported photos and are not automatically removed. Stop the importer before inspecting or removing abandoned temporary files.

The archive's `import-log.jsonl` records source/destination paths, verification hashes, errors, and deletions. Keep this local: it can reveal photo names and dates. Source directories and camera database files are never removed. Do not edit the source or archive while an import is running. Verified moves provide one archive copy, not a second backup; network sharing and backups are separate setup steps.

## Development

```bash
python3 -m pip install -e .
python3 -m unittest discover -s tests -v
```

Tests use temporary directories and synthetic image metadata, covering verification, move/copy behavior, resuming, collisions, corruption, interrupted publication, changing sources, missing metadata, low space, symlinks, locking, configuration, card discovery, and service generation. They do not access a real SD card or enable a service. CI runs on multiple Python versions.

## Upgrading or uninstalling

Stop the timer and service before upgrading the installed package, then re-enable the timer. To remove the automatic routine, disable it, stop the service, remove `~/.config/systemd/user/camera-card-importer.service` and `camera-card-importer.timer`, and run `systemctl --user daemon-reload`. Your archive and configuration are not removed.
