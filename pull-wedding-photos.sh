#!/usr/bin/env bash
# Pull the wedding photos from the MacBook into the no_auto_delete staging
# folder, then import them into the archive.
#
# The pull is incremental: rsync only transfers new/changed photos, so
# phased uploads cost only the delta. The importer files everything by
# capture date and (because the folder is named no_auto_delete) keeps the
# originals, so the mirror stays intact for the next pull.
set -euo pipefail

MACBOOK="shashank@shashanks-macbook-pro"
SOURCE='/Users/shashank/Documents/Codex/2026-11-02/i-have-smuglinks-with-my-wedding-2/outputs/Kavya-Shashank/Wedding timeline'
# Pull into a named subfolder so multiple sources can coexist under no_auto_delete.
DEST="${HOME}/Pictures/CameraInbox/no_auto_delete/wedding-timeline"

mkdir -p "$DEST"
echo "Pulling from ${MACBOOK}:${SOURCE}"
# macOS ships openrsync, which does not understand GNU rsync's --info option;
# use the portable progress flag instead. --delete keeps the local mirror exact,
# and only new/changed photos transfer on later pulls.
rsync -a --delete --progress \
  -e ssh \
  "${MACBOOK}:${SOURCE}/" "${DEST}/"

echo
echo "Pull complete. The camera-staging-import timer will import the new"
echo "photos from the inbox automatically within ~30 seconds."