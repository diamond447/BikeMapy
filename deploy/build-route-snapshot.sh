#!/usr/bin/env sh
# Lean mode: rebuild the static route map when public routes changed (Celery beat
# does this otherwise). Run every few minutes; it only queries when nothing changed.
set -eu
compose="$(dirname "$0")/compose.sh"
# A backup or restore stops the backend for a while; the next run catches up.
if [ -z "$("$compose" ps --status running --quiet backend)" ]; then
  echo "backend is not running; skipped"
  exit 0
fi
exec "$compose" exec -T backend python backend/manage.py build_route_snapshot
