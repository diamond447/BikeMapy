#!/usr/bin/env sh
# Lean mode: rebuild the static route map when public routes changed (Celery beat
# does this otherwise). Run every few minutes; it only queries when nothing changed.
set -eu
compose="$(dirname "$0")/compose.sh"
running() {
  [ -n "$("$compose" ps --status running --quiet backend)" ]
}
# A backup or restore stops the backend for a while; the next run catches up.
if ! running; then
  echo "backend is not running; skipped"
  exit 0
fi
if "$compose" exec -T backend python backend/manage.py build_route_snapshot; then
  exit 0
else
  status=$?
fi
# Stopped while building (a backup started): not a failure, the next run builds.
if ! running; then
  echo "backend stopped during the build; skipped"
  exit 0
fi
exit "$status"
