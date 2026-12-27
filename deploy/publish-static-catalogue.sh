#!/usr/bin/env bash
# Export the public catalogue and publish it to the bucket the static site reads, such as
# R2. Run it from a timer and after a removal; it uploads nothing when nothing changed.
#   publish-static-catalogue.sh <directory of its own> <rclone remote:bucket>
# <directory>/.published is touched whenever the bucket is known to hold the current
# catalogue: watch its age, and delete it to compare every file with the bucket again.
# The administration shows the state of the last run and can ask for one, through
# PUBLISH_DIR (the backend's /app/publish): start this script when `request` appears there.
set -Eeuo pipefail
source_dir="${1:?directory for the exported catalogue}"
remote="${2:?rclone destination, for example r2:bikemapy}"
COMPOSE="${COMPOSE:-$(dirname "$0")/compose.sh}"

PUBLISH_DIR="${PUBLISH_DIR:-$(dirname "$0")/../publish}"

mkdir -p "$source_dir" "$PUBLISH_DIR"
source_dir=$(realpath "$source_dir")
# First of all: whatever waits for the file would start a failing run again and again.
rm -f "$PUBLISH_DIR/request"
exec 9>"$source_dir.lock"
flock -w 600 9 || { echo "another run still publishes" >&2; exit 1; }

# As in build-route-snapshot.sh: a backup or restore stops the backend for a while.
if [[ -z "$($COMPOSE ps --status running --quiet backend)" ]]; then
  echo "backend is not running; skipped"
  exit 0
fi

# Add key=value pairs to status.json; numbers stay numbers.
status="$PUBLISH_DIR/status.json"
report() {
  local old
  old=$(jq -ce objects "$status" 2>/dev/null) || old="{}"
  jq -cn --argjson old "$old" '$old + ([$ARGS.positional[] | capture("^(?<key>[a-z_]+)=(?<value>.*)$"; "s")
    | .value |= (tonumber? // .)] | from_entries)' --args "$@" >"$status.tmp"
  mv "$status.tmp" "$status"
}
problem="The run failed; its log on the host says why."
finish() {
  local code=$?
  if ((code == 0)); then
    report state=done "finished_at=$(date +%s)" message=
  else
    report state=failed "finished_at=$(date +%s)" "message=$problem"
  fi
}
report state=running "started_at=$(date +%s)" message=
trap finish EXIT

# The container has the GPX volume and the database, the host has rclone.
$COMPOSE run --rm --no-deps -T --volume "$source_dir:/catalogue" \
  backend python backend/manage.py export_static_catalogue /catalogue

# These two name every other file. The bucket is asked each time, so a token that no
# longer works is noticed now and not when a route has to go.
pointers() { cat "$1/snapshot/current.json" "$1/current.json"; }
published="$source_dir/.published"
state=$(echo "$remote"; pointers "$source_dir")
online=$(rclone cat "$remote/current.json") || online=""
if [[ "$state" == "$(cat "$published" 2>/dev/null)" && "$online" == "$(<"$source_dir/current.json")" ]]; then
  touch "$published"
  exit 0
fi

# Names under a prefix of the bucket; none when the prefix does not exist yet (3).
online_files() {
  rclone lsf --recursive --files-only --fast-list "$remote/$1" 2>/dev/null || [[ $? -eq 3 ]]
}
# An export that lost many routes is more likely a fault than a clean-up, and visitors
# would see it at once. The files are <route>.<hash>.json; an interrupted upload leaves
# two of them for a changed route. Without the GPX volume every route is exported, but
# none with its file.
count_routes() { cut -d. -f1 | sort -u | wc -l; }
routes=$(find "$source_dir/r" -name '*.json' -printf '%f\n' | count_routes)
online_routes=$(online_files r | count_routes)
gpx=$(find "$source_dir" -path "$source_dir/gpx/*" -name '*.gpx' | wc -l)
online_gpx=$(online_files gpx | wc -l)
if ((routes == 0 || routes * 10 < online_routes * 9 || gpx * 10 < online_gpx * 9)) \
  && [[ -z "${ALLOW_FEWER:-}" ]]; then
  problem="Only $routes routes and $gpx GPX files to publish, $online_routes and $online_gpx are online;"
  problem+=" run it with ALLOW_FEWER=1 if that is right"
  echo "$problem" >&2
  exit 2
fi

# Half an hour, though the names never change meaning: a removed route must leave the
# caches within the hour.
content=(--header-upload "Cache-Control: public, max-age=1800")
pointer=(--header-upload "Cache-Control: public, max-age=60")
# One listing of the bucket, not one per GPX directory: R2 charges for listings.
common=(--checksum --fast-list --stats-one-line --stats=0)
unfinished=(--exclude ".*" --exclude ".build-*/**")

# The new files first, then the pointers to them. Visitors see the old catalogue until
# the last pointer changes and the new one from then on.
rclone copy "${common[@]}" "${content[@]}" "${unfinished[@]}" --exclude current.json \
  --exclude "/pages.json" --exclude "/gpx/**" "$source_dir" "$remote"
if [[ -d "$source_dir/gpx" ]]; then
  rclone copy "${common[@]}" "${content[@]}" \
    --header-upload "Content-Type: application/gpx+xml" \
    --header-upload "Content-Disposition: attachment" "$source_dir/gpx" "$remote/gpx"
fi
for name in pages.json snapshot/current.json current.json; do
  rclone copyto "${common[@]}" "${pointer[@]}" "$source_dir/$name" "$remote/$name"
done
report "published_at=$(date +%s)" "routes=$routes" "gpx=$gpx"
# Then delete what the pointers no longer name, once caches have let the old ones go.
sleep "${GRACE_SECONDS:-90}"
rclone sync "${common[@]}" "${content[@]}" "${unfinished[@]}" "$source_dir" "$remote"
echo "$state" >"$published"
echo "Published $routes routes and $gpx GPX files"
