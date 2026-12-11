#!/usr/bin/env bash
# Create, or update, the read-only PostgreSQL role api-rs connects as, from
# API_RS_POSTGRES_USER and API_RS_POSTGRES_PASSWORD in deploy/.env.production
# (deploy/api-rs-reader.sql has the grants). Safe to run again; run it after
# every migration and restore, since grants go with the tables they are on.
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

# PostgreSQL stores a SCRAM verifier either way; sending one means no server
# log can ever show the password itself.
verifier="$(API_RS_PASSWORD="$password" python3 -c '
import base64, hashlib, hmac, os
password, salt, rounds = os.environ["API_RS_PASSWORD"].encode(), os.urandom(16), 4096
salted = hashlib.pbkdf2_hmac("sha256", password, salt, rounds)
client = hmac.new(salted, b"Client Key", "sha256").digest()
server = hmac.new(salted, b"Server Key", "sha256").digest()
b64 = lambda raw: base64.b64encode(raw).decode()
print(f"SCRAM-SHA-256${rounds}:{b64(salt)}${b64(hashlib.sha256(client).digest())}:{b64(server)}")
')"

# Over stdin, so neither value is in a process list.
{
  printf "SET api_rs.reader = '%s';\nSET api_rs.password = '%s';\n" "$reader" "$verifier"
  cat "$deploy_dir/api-rs-reader.sql"
} | $COMPOSE exec -T db psql --username="$owner" --dbname="$database" \
  --set=ON_ERROR_STOP=1 --quiet
echo "Role $reader can read the catalogue of $database."
