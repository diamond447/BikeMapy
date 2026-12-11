#!/usr/bin/env sh
# Docker Compose for the production stack. BIKEMAPY_LEAN=true adds compose.lean.yml,
# BIKEMAPY_API_RS=true adds compose.api-rs.yml and BIKEMAPY_API_RS_ROUTES=true
# compose.api-rs-routes.yml.
set -eu
deploy_dir="$(dirname "$0")"
env_file="${BIKEMAPY_COMPOSE_ENV_FILE:-$deploy_dir/.env.production}"
enabled() { grep -Eqx "$1=(true|1)" "$env_file" 2>/dev/null; }
# Prepended in reverse, so the production file comes first and overlays follow.
if enabled BIKEMAPY_API_RS_ROUTES; then
  set -- -f "$deploy_dir/compose.api-rs-routes.yml" "$@"
fi
if enabled BIKEMAPY_API_RS; then
  set -- -f "$deploy_dir/compose.api-rs.yml" "$@"
fi
if enabled BIKEMAPY_LEAN; then
  set -- -f "$deploy_dir/compose.lean.yml" "$@"
fi
set -- -f "$deploy_dir/compose.production.yml" "$@"
exec docker compose --env-file "$env_file" "$@"
