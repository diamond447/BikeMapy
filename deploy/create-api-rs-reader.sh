#!/usr/bin/env bash
# Create, or update, the read-only PostgreSQL role api-rs connects as, from
# API_RS_POSTGRES_USER and API_RS_POSTGRES_PASSWORD in deploy/.env.production.
# Safe to run again: it only sets the password and the read-only grants.
#
# The role reads through the built-in pg_read_all_data role, so the database
# holds no grants for it: dumps, restores and the restore drill stay as they
# are. Membership lives in the cluster, so run this again after restoring into
# a new database volume.
set -Eeuo pipefail

deploy_dir="$(dirname "$0")"
COMPOSE="${COMPOSE:-$deploy_dir/compose.sh}"
env_file="${BIKEMAPY_COMPOSE_ENV_FILE:-$deploy_dir/.env.production}"
setting() { sed -n "s/^$1=//p" "$env_file" | tail -n 1; }

owner="$(setting POSTGRES_USER)"
owner="${owner:-bikemapy}"
database="$(setting POSTGRES_DB)"
database="${database:-bikemapy}"
reader="$(setting API_RS_POSTGRES_USER)"
password="$(setting API_RS_POSTGRES_PASSWORD)"

# Both end up inside SQL, so only plain names and passwords pass.
if [[ ! "$reader" =~ ^[a-z_][a-z0-9_]{0,62}$ ]]; then
  echo "Set API_RS_POSTGRES_USER in $env_file to a lowercase role name, e.g. bikemapy_reader" >&2
  exit 1
fi
if [[ "$reader" == "$owner" ]]; then
  echo "API_RS_POSTGRES_USER must differ from POSTGRES_USER ($owner)" >&2
  exit 1
fi
if [[ ! "$password" =~ ^[A-Za-z0-9_.~+/=-]{24,}$ ]]; then
  echo "Set API_RS_POSTGRES_PASSWORD in $env_file to at least 24 characters of" \
    "letters, digits and _.~+/=- (e.g. openssl rand -base64 32)" >&2
  exit 1
fi

# The SQL goes over stdin, so the password is never in a process list.
$COMPOSE exec -T db psql --username="$owner" --dbname="$database" \
  --set=ON_ERROR_STOP=1 --quiet <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$reader') THEN
    CREATE ROLE $reader;
  END IF;
END
\$\$;
ALTER ROLE $reader WITH LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE
  NOREPLICATION NOBYPASSRLS PASSWORD '$password';
GRANT pg_read_all_data TO $reader;
ALTER ROLE $reader SET default_transaction_read_only = on;
SQL
echo "Role $reader can read $database. Restart api-rs to connect as it: $COMPOSE up -d api-rs"
