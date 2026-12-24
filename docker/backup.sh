#!/bin/bash
# Daily backup of the LitWatch site running in Docker.
#   - bench backup --with-files inside the backend container
#   - copies the new set to ~/litwatch-backups/<YYYYmmdd_HHMM>/ on the host, keeps KEEP_DAYS days
#   - copies it off the droplet with rclone to the remote "offsite" (if configured), keeps OFFSITE_KEEP_DAYS days there
# Cron (user frappe): 30 2 * * * /home/frappe/frappe-bench/backup.sh >> /home/frappe/litwatch-backups/backup.log 2>&1
set -euo pipefail

COMPOSE_DIR=$(dirname "$(readlink -f "$0")")   # the folder with compose.yaml and .env (this script sits there)
SITE=dev.litwatch.com
DEST=/home/frappe/litwatch-backups
KEEP_DAYS=7
OFFSITE_REMOTE=offsite                 # rclone remote name (rclone config)
OFFSITE_PATH=litwatch-backups          # bucket/folder on that remote
OFFSITE_KEEP_DAYS=30

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

cd "$COMPOSE_DIR"
mkdir -p "$DEST" && chmod 700 "$DEST"

log "backup start"
docker compose exec -T backend bench --site "$SITE" backup --with-files >/dev/null

# newest set inside the container, e.g. 20261222_023001-dev_litwatch_com
PREFIX=$(docker compose exec -T backend bash -c "ls -t sites/$SITE/private/backups | head -1 | cut -d- -f1-2" | tr -d '\r')
[ -n "$PREFIX" ] || { log "ERROR: no backup found in the container"; exit 1; }

OUT="$DEST/$(date +%Y%m%d_%H%M)"
mkdir -p "$OUT"
docker compose exec -T backend bash -c "cd sites/$SITE/private/backups && tar cf - $PREFIX*" | tar xf - -C "$OUT"
chmod 600 "$OUT"/*
gzip -t "$OUT"/*-database.sql.gz
log "saved $(ls "$OUT" | wc -l) files, $(du -sh "$OUT" | cut -f1) in $OUT"

# keep a week on the droplet
find "$DEST" -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" -exec rm -rf {} +

# off the droplet
if command -v rclone >/dev/null && rclone listremotes | grep -qx "$OFFSITE_REMOTE:"; then
	rclone copy "$OUT" "$OFFSITE_REMOTE:$OFFSITE_PATH/$(basename "$OUT")"
	rclone delete --min-age "${OFFSITE_KEEP_DAYS}d" "$OFFSITE_REMOTE:$OFFSITE_PATH"
	rclone rmdirs --leave-root "$OFFSITE_REMOTE:$OFFSITE_PATH"
	log "copied off-site to $OFFSITE_REMOTE:$OFFSITE_PATH/$(basename "$OUT")"
else
	log "WARNING: rclone remote '$OFFSITE_REMOTE' not set up: backup kept on the droplet only"
fi
log "backup done"
