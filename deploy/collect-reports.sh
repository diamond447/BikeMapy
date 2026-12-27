#!/usr/bin/env bash
# Collect the reports visitors sent to the static site: move them out of the private
# bucket and into the administration. A file that cannot be imported stays in the
# directory and the script fails.
#   collect-reports.sh <directory for the collected files> <rclone remote:bucket>
set -Eeuo pipefail
directory="${1:?directory for the collected files}"
remote="${2:?rclone source, for example r2:bikemapy-reports}"
COMPOSE="${COMPOSE:-$(dirname "$0")/compose.sh}"

umask 077
mkdir -p "$directory"
directory=$(realpath "$directory")
rclone move --checksum --include '/*.json' "$remote" "$directory"
[[ -n "$(find "$directory" -maxdepth 1 -name '*.json' -print -quit)" ]] || exit 0
$COMPOSE run --rm --no-deps -T --volume "$directory:/reports" \
  backend python backend/manage.py import_reports /reports
