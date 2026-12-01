#!/usr/bin/env bash
# Back up the Svetrix data folder to a dated tar.gz with a sha256 file, then check it reads back.
# Usage: scripts/backup-data.sh [DATA_DIR] [DEST_DIR]
# Defaults: DATA_DIR=~/svetrix-data  DEST_DIR=~/svetrix-backups
# A copy on the same disk does not protect against disk loss: point DEST_DIR at another drive.
set -euo pipefail
data="${1:-$HOME/svetrix-data}"
dest="${2:-$HOME/svetrix-backups}"
mkdir -p "$dest"
out="$dest/svetrix-data-$(date +%Y%m%d-%H%M).tar.gz"
cd "$data"
items=()
for item in recorded store raw holidays.txt; do
  [ -e "$item" ] && items+=("$item")
done
tar -czf "$out" "${items[@]}"
shasum -a 256 "$out" | tee "$out.sha256"
tar -tzf "$out" > /dev/null && echo "archive reads back: $out"
