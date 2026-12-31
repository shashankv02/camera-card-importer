#!/usr/bin/env bash
# Backup the photo archive to the USB drive.
#
# Usage: ./backup-usb.sh
#
# The drive must be mounted at /media/shashank/USB DISK (plug it in; the
# desktop automounts it). The sync is a mirror: files deleted from the
# archive are also removed from the drive, keeping the two in sync.
# Run it as often as you like — it is safe to re-run and only copies
# what changed (rsync checksums verify integrity).
set -euo pipefail

SRC="${HOME}/Pictures/CameraArchive"
MNT="/media/shashank/USB DISK"
DST="${MNT}/CameraArchive"
LOG="${HOME}/.local/state/camera-card-importer/usb-backup.log"

if ! mountpoint -q "$MNT"; then
    echo "USB drive is not mounted at '$MNT'. Plug it in and try again." >&2
    exit 1
fi

free_kb=$(df --output=avail -k "$MNT" | tail -1)
src_kb=$(du -sk "$SRC" | cut -f1)
if (( src_kb > free_kb * 90 / 100 )); then
    echo "Not enough free space on the drive: archive is $((src_kb/1024/1024)) GB," >&2
    echo "drive has $((free_kb/1024/1024)) GB free. Free space first." >&2
    exit 1
fi

mkdir -p "$DST"
{
    echo "=== $(date -Is) backup start ==="
    # Mirror the archive; --info=progress2 gives a single progress line.
    # -h is human-readable; checksums verify every transferred byte.
    rsync -a --delete --info=progress2,stats2 "$SRC/" "$DST/"
    echo "=== $(date -Is) backup done ==="
} 2>&1 | tee -a "$LOG"

echo
echo "Backup complete. Drive contents:"
df -h "$MNT" | tail -1
du -sh "$DST"