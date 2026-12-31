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
python3 -m venv --system-site-packages ~/.local/share/camera-card-importer/venv
~/.local/share/camera-card-importer/venv/bin/python -m pip install -e .
```

On Ubuntu, if `venv` is unavailable, install `python3-venv` first. Keep the virtual environment at this path: the automatic service records its Python executable. This is an editable installation: the service and indicator use this Git checkout directly. Keep the checkout at its installed path. There is only one maintained copy of the application code; settings live separately in your configuration file.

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
  "reserve_bytes": 1073741824,
  "source_path": null
}
```

Set `"source_path"` to an absolute (or `~/`) directory to import from a folder instead of scanning for a card by UUID — for example an iPhone staging share copied in over SMB. In folder mode `card_uuid` is still required by the schema but ignored; the importer never runs `lsblk`. Source and destination must not overlap, hidden files and symlinks are still skipped, and `remove_originals` deletes the staged files after each verified import.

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


## Ubuntu top-bar indicator

The optional desktop frontend shows a camera icon and the current percentage in the top bar. Its menu includes **Show progress**, **Import now**, **Pause imports / Resume automatic imports**, and **Open archive**. The progress window shows verified photo counts, the current filename, and whether the worker is copying, verifying, or removing a verified original. Progress is measured by processed photo count, not bytes or estimated time. Completion, review, and error notifications use the desktop notification system.

Install the desktop bindings on Ubuntu:

```bash
sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1
```

The virtual environment must use `--system-site-packages` as shown above so it can access Ubuntu's GTK bindings. The Ubuntu AppIndicators GNOME extension must be enabled (it is included with the standard Ubuntu desktop).

Install and start both the import routine and the indicator:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer install-service --indicator --enable
```

The indicator starts with your graphical session. You can also launch **Camera Card Importer** from Ubuntu's application launcher, or run:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer indicator
```

**Pause imports** disables automatic checks and stops the current worker. Verified photos remain saved; interrupted transfers can be resumed safely. **Import now** runs once without changing whether automatic checks are enabled. **Resume automatic imports** enables the timer and starts a pass immediately. **Hide indicator** closes only the UI and leaves importing unchanged. Closing the progress window returns to the top-bar icon.

The indicator's service is `camera-card-importer-indicator.service`. Worker and UI communicate through atomic, user-local JSON snapshots under `~/.local/state/camera-card-importer/` (or `$XDG_STATE_HOME`). No photo data is sent to a server. The UI uses the same config and installed package as the worker. One configured timer and indicator are supported per user.

The optional binding can also be supplied in `~/.local/share/camera-card-importer/typelibs/` when the matching Ubuntu shared library is already installed. Normal installations should prefer the distribution package above.

### Update the single Git-backed installation

Pause the timer and worker and stop the indicator before changing code:

```bash
systemctl --user disable --now camera-card-importer.timer
systemctl --user stop camera-card-importer.service camera-card-importer-indicator.service
git pull --ff-only
~/.local/share/camera-card-importer/venv/bin/python -m pip install -e .
~/.local/share/camera-card-importer/venv/bin/camera-card-importer install-service --indicator --enable
```

Run `git pull` and `pip install -e .` from your original checkout. Personal card UUIDs, archive locations, photos and logs belong outside the repository. When migrating from another importer, disable its timer and stop its worker first; do not run two independently configured importers against the same card.


## Photo Review: reusable, read-only blur screening

Choose **Photo Review…** from the camera's top-bar menu, then **Scan archive**. The scanner checks the entire configured archive. It analyzes only new or changed photos; unchanged photos reuse their saved scores and review decisions. Scanning is manual in this release, not automatically triggered by imports.

The review window includes:

- Thumbnail previews and per-file sharpness scores, sorted from lowest upwards.
- Adjustable **Flag scores below** threshold (an initial heuristic of 100, not a universal cutoff).
- Candidates, All photos, Flagged, and Scan errors filters, with paginated results.
- **Mark keep**, **Flag for review**, **Hide from list**, **Reset decision**. These save labels only.
- **Delete files…** removes the ticked photos (or the selected one) from the archive: **Move to Trash** by default (recoverable), or **Delete permanently** if you confirm that option.
- Matching RAW/JPEG files grouped by directory and filename stem; labels apply to the pair.
- **Open original** to inspect the selected file in your desktop viewer.
- Scan progress and cancellation. Partial results are saved and reused next time.

**Photo Review never moves, modifies, or deletes archive photos on its own.** Scanning, filtering, and label decisions are read-only with respect to your files. The only action that changes photos is the explicit **Delete files…** button, which you invoke per selection and confirm in a dialog (Trash by default). Deletions are permanent operating-system operations: there is no in-app undo for **Delete permanently**, and trashed files can still be restored from your desktop Trash. The importer's separately configured removal of verified SD-card originals is unchanged.

### How blur screening works

Pillow decodes an image/preview, corrects orientation, and downsizes it. NumPy computes the variance of a signed four-neighbour Laplacian on grayscale pixels normalized to a maximum 768-pixel edge. Low scores indicate less edge detail. Sony ARW files use ExifTool's embedded `JpgFromRaw` JPEG, falling back to `PreviewImage`; this evaluates the camera's preview rendering rather than demosaicing the RAW sensor data. JPEG and TIFF are read directly. Files that cannot be decoded appear under Scan errors, not as blurry candidates.

Install RAW preview support on Ubuntu if needed:

```bash
sudo apt install libimage-exiftool-perl
```

Intentional background blur, smooth subjects, low contrast, noise, sharpening, JPEG compression, and preview resolution affect scores. This is a lightweight screening heuristic, not subject/eye-focus detection or an automatic quality judgment. The normalized preview cannot replace inspecting the original at full resolution. See the [Laplacian operator explanation](https://docs.opencv.org/5.0/tutorials/imgproc/imgtrans/laplace_operator/laplace_operator.html) and [ExifTool documentation](https://exiftool.sourceforge.net/exiftool_pod.html) for the underlying operations. Tune the threshold to your photos and review candidates yourself. Similar-shot/burst ranking is not implemented; RAW/JPEG pairing uses filename stems, not visual similarity.

Scores, cached previews, the threshold, and decisions are kept in a local SQLite database under the archive's `~/.local/state/camera-card-importer/.../photo-review/` directory (or `$XDG_STATE_HOME`). Nothing is uploaded. Changed file size/timestamps/identity or a changed scoring algorithm invalidate that file's cache and reset its review decision. Successful full scans hide missing files from results; cancelled scans preserve the previous index. Errors are retried on later scans. New previews can leave older cache images behind; cache files are separate from your photos.

For a scan without the window:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer review-scan
```

Open the review window directly:

```bash
~/.local/share/camera-card-importer/venv/bin/camera-card-importer review
```

Both commands accept `--config /path/to/config.json`. A lock prevents overlapping scans for the same archive. A window opened during a command-line scan displays its progress; stop that external scan with Ctrl+C in its terminal. GUI-started scans can be stopped with **Stop scan**. Review can run independently of the SD card; it scans your hard-drive archive.
