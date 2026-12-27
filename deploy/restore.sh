#!/usr/bin/env bash
# Restore one snapshot to an explicitly selected Compose environment.
set -Eeuo pipefail
: "${1:?Usage: restore.sh BACKUP_ID}"
BACKUP_ID="$1"
# The identifier is interpolated into file names and container shell commands.
if [[ ! "$BACKUP_ID" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$ ]]; then
  echo "BACKUP_ID must be 1-64 characters of letters, digits, '.', '_' or '-'" >&2
  exit 2
fi
BACKUP_DIR="${BACKUP_DIR:-$(pwd)/backup}"
test -d "$BACKUP_DIR"
BACKUP_DIR="$(cd "$BACKUP_DIR" && pwd -P)"
COMPOSE="${COMPOSE:-$(dirname "$0")/compose.sh}"
GPX_VOLUME="${GPX_VOLUME:-bikemapy_gpx_data}"
POSTGRES_DB="${POSTGRES_DB:-bikemapy}"
POSTGRES_USER="${POSTGRES_USER:-bikemapy}"
# Only the services of the active model; lean mode has no worker, beat or Redis.
active_services() { $COMPOSE config --services | grep -xE "$1" | tr '\n' ' '; }
# api-rs only reads, but must not serve a half-restored database either.
writers="$(active_services 'backend|worker|beat|api-rs')"
stores="$(active_services 'db|redis')"
RESTORE_ATTEMPT_ID="${RESTORE_ATTEMPT_ID:-$(date -u +%Y%m%dT%H%M%SZ)-$$}"
db_file="$BACKUP_DIR/db-${BACKUP_ID}.dump"
gpx_file="$BACKUP_DIR/gpx-${BACKUP_ID}.tar.gz"
manifest="$BACKUP_DIR/manifest-${BACKUP_ID}.json"
test -s "$db_file" && test -s "$gpx_file" && test -s "$manifest"
db_sum="$(jq -r .database_sha256 "$manifest")"
gpx_sum="$(jq -r .gpx_sha256 "$manifest")"
test "$db_sum" = "$(sha256sum "$db_file" | awk '{print $1}')"
test "$gpx_sum" = "$(sha256sum "$gpx_file" | awk '{print $1}')"
verify_gpx_archive() {
  # Archives are relative to the volume root and therefore contain media/;
  # extracting one under /data recreates /app/storage/media exactly.
  bash "$(dirname "$0")/validate-gpx-archive.sh" "$gpx_file"
}
verify_gpx_archive

echo "Stopping writers before restoring backup $BACKUP_ID"
$COMPOSE stop $writers
before_file="$BACKUP_DIR/gpx-before-restore-${BACKUP_ID}-${RESTORE_ATTEMPT_ID}.tar.gz"
before_db_file="$BACKUP_DIR/db-before-restore-${BACKUP_ID}-${RESTORE_ATTEMPT_ID}.dump"
before_file_name="$(basename "$before_file")"
before_db_file_name="$(basename "$before_db_file")"
rollback_db_ready=0
rollback_gpx_ready=0
rm -f "$BACKUP_DIR"/db-before-restore-${BACKUP_ID}-*.dump.part \
  "$BACKUP_DIR"/gpx-before-restore-${BACKUP_ID}-*.tar.gz.part
admin_sql() {
  $COMPOSE exec -T db psql --username="$POSTGRES_USER" --dbname=postgres --quiet \
    --set=ON_ERROR_STOP=1 "$@"
}
# Into an empty database. Over the running one, pg_restore --clean fails as soon as a
# later release has added a table: the dump does not know it, and its foreign keys
# keep the older tables from being dropped. It takes the place of the running one only
# when all of it is loaded, so a restore killed on the way leaves that one whole.
load_database() {
  local new_db="${POSTGRES_DB}_restore"
  admin_sql --command="DROP DATABASE IF EXISTS \"$new_db\" WITH (FORCE)" \
    --command="CREATE DATABASE \"$new_db\"" \
    && $COMPOSE exec -T db pg_restore --username="$POSTGRES_USER" --exit-on-error \
      --no-owner --no-privileges --dbname="$new_db" "/backup/$1" \
    && admin_sql --command="DROP DATABASE IF EXISTS \"$POSTGRES_DB\" WITH (FORCE)" \
      --command="ALTER DATABASE \"$new_db\" RENAME TO \"$POSTGRES_DB\""
}
restore_previous_gpx() {
  if (( rollback_gpx_ready )) && [[ -s "$before_file" ]]; then
    docker run --rm -v "${GPX_VOLUME}:/data" -v "$BACKUP_DIR:/backup:ro" alpine \
      sh -c "find /data -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar xzf /backup/$before_file_name -C /data" \
      || echo "WARNING: automatic GPX rollback failed; restore $before_file manually" >&2
  fi
}
restore_previous_database() {
  if (( rollback_db_ready )) && [[ -s "$before_db_file" ]]; then
    $COMPOSE start $stores >/dev/null 2>&1 || true
    load_database "$before_db_file_name" \
      || echo "WARNING: automatic database rollback failed; restore $before_db_file manually" >&2
  fi
}
restore_previous_state() {
  $COMPOSE stop $writers >/dev/null 2>&1 || true
  restore_previous_database
  restore_previous_gpx
  echo "Restore failed; production writers remain stopped and paired pre-restore backups are available" >&2
}
trap restore_previous_state ERR
$COMPOSE start $stores
$COMPOSE exec -T db pg_dump --username="$POSTGRES_USER" --format=custom \
  --file="/backup/$before_db_file_name.part" "$POSTGRES_DB"
test -s "$BACKUP_DIR/$before_db_file_name.part"
mv -f "$BACKUP_DIR/$before_db_file_name.part" "$before_db_file"
rollback_db_ready=1
docker run --rm -v "${GPX_VOLUME}:/data:ro" -v "$BACKUP_DIR:/backup" alpine \
  tar czf "/backup/$before_file_name.part" -C /data .
test -s "$BACKUP_DIR/$before_file_name.part"
mv -f "$BACKUP_DIR/$before_file_name.part" "$before_file"
rollback_gpx_ready=1
# Without grants: the api-rs reader may not exist in this cluster yet, and its
# grants are made again below.
load_database "db-${BACKUP_ID}.dump"
docker run --rm -v "${GPX_VOLUME}:/data" -v "$BACKUP_DIR:/backup:ro" alpine \
  sh -c 'find /data -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar xzf "/backup/gpx-'"$BACKUP_ID"'.tar.gz" -C /data'
test -s "$before_file"
test -s "$before_db_file"
if [[ " $writers " == *" api-rs "* ]]; then
  COMPOSE="$COMPOSE" bash "$(dirname "$0")/create-api-rs-reader.sh" \
    || echo "WARNING: api-rs reader grants failed; run deploy/create-api-rs-reader.sh" >&2
fi
$COMPOSE up -d $writers proxy
trap - ERR
echo "Restore completed; pre-restore GPX archive: $before_file; verify /health/ready/ and representative route reads before reopening traffic"
