#!/usr/bin/env bash
# Create a verified PostgreSQL and GPX snapshot on the production host.
set -Eeuo pipefail

BACKUP_DIR="${BACKUP_DIR:-$(pwd)/backup}"
BACKUP_ID="${BACKUP_ID:-$(date -u +%Y%m%dT%H%M%SZ)}"
COMPOSE="${COMPOSE:-$(dirname "$0")/compose.sh}"
GPX_VOLUME="${GPX_VOLUME:-bikemapy_gpx_data}"
POSTGRES_DB="${POSTGRES_DB:-bikemapy}"
POSTGRES_USER="${POSTGRES_USER:-bikemapy}"
mkdir -p "$BACKUP_DIR"
BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd -P)"
failure_marker="$BACKUP_DIR/backup-failed-${BACKUP_ID}"
on_failure() {
  rm -f "$BACKUP_DIR/db-${BACKUP_ID}.dump.part" "$BACKUP_DIR/gpx-${BACKUP_ID}.tar.gz.part"
  printf 'backup_id=%s\nfailed_at=%s\n' "$BACKUP_ID" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$failure_marker"
  echo "Backup failed; see $failure_marker" >&2
}
trap on_failure ERR
db_file="$BACKUP_DIR/db-${BACKUP_ID}.dump"
gpx_file="$BACKUP_DIR/gpx-${BACKUP_ID}.tar.gz"
# Docker would create a missing volume and archive it empty.
docker volume inspect "$GPX_VOLUME" >/dev/null
# The site keeps running: pg_dump reads one consistent snapshot, and a GPX file is
# written before the row that names it and never changed. Archived after the dump,
# the files therefore cover every row in it.
$COMPOSE exec -T db pg_dump --username="$POSTGRES_USER" --format=custom \
  --file="/backup/db-${BACKUP_ID}.dump.part" "$POSTGRES_DB"
# The archive root is the volume root (/app/storage in production). Keep
# media/ in the archive so Django storage keys resolve after extraction.
docker run --rm -v "${GPX_VOLUME}:/data:ro" -v "$BACKUP_DIR:/backup" alpine \
  tar czf "/backup/gpx-${BACKUP_ID}.tar.gz.part" -C /data .
test -s "$BACKUP_DIR/db-${BACKUP_ID}.dump.part"
test -s "$BACKUP_DIR/gpx-${BACKUP_ID}.tar.gz.part"
mv -f "$BACKUP_DIR/db-${BACKUP_ID}.dump.part" "$db_file"
mv -f "$BACKUP_DIR/gpx-${BACKUP_ID}.tar.gz.part" "$gpx_file"
BACKUP_DIR="$BACKUP_DIR" BACKUP_ID="$BACKUP_ID" \
  bash "$(dirname "$0")/write-backup-manifest.sh"
rm -f "$failure_marker"
echo "Created verified backup $BACKUP_ID in $BACKUP_DIR"
