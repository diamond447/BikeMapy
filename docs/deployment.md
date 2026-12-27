# Deployment and operations

No workflow deploys production. The operator picks an image, deploys it on the
host and promotes the frontend by hand.

## Backend image

After `Quality checks` passes for a push to `main`, the `Backend image`
workflow publishes the commit it tested:

```text
ghcr.io/diamond447/bikemapy-backend:sha-<full-commit-sha>
```

Tags are never overwritten; deploy the digest recorded in the workflow's
`manifest.json` (`image@sha256:…`), never a floating tag. The image holds the
locked environment, `backend/`, `scripts/` and the collected static files.
It contains no uv and no GDAL tools, so commands inside it call `python`,
`gunicorn` and `celery` directly.

## Frontend (Cloudflare Pages)

| Setting | Value |
| --- | --- |
| Root directory | `frontend` |
| Build command | `pnpm install --frozen-lockfile && pnpm build:pages` |
| Output directory | `dist` |
| `VITE_API_URL` | public API origin (HTTPS) |
| `VITE_PUBLIC_SITE_URL` | canonical site URL |
| `VITE_ENABLE_REPORTS` | `true` only when reporting is enabled |
| `VITE_TURNSTILE_SITE_KEY` | public Turnstile key, if reports are enabled |
| `VITE_CF_WEB_ANALYTICS_TOKEN` | optional |

`build:pages` builds the production variables only on `main`; every other
branch builds a read-only preview without the report form. Never put a server
secret in a `VITE_*` variable. Keep automatic production deployment off and
promote a reviewed build from the Pages dashboard.

The Pages Functions in `frontend/functions/` add route metadata to shared
route URLs and serve the sitemap. They need `PUBLIC_API_ORIGIN` and
`PUBLIC_SITE_URL` (or the `VITE_*` equivalents).

### Without the API

With `VITE_STATIC_CATALOGUE_URL` (the public URL of the catalogue, ending in `/`)
the site needs no public API; the database and the administration stay. Once, in
Cloudflare:

1. Create the bucket for the catalogue and give it a custom domain (`r2.dev` addresses
   are rate-limited), and a second, private bucket for the route reports.
2. Add a cache rule for that domain: "Eligible for cache" with Edge TTL "Use
   cache-control header if present, bypass cache if not", and Browser TTL "Respect
   origin". Without it JSON, GPX and map tiles are not cached and every request reads
   the bucket.
3. Give the bucket the CORS policy below.
4. Create an R2 API token for the host, "Object Read & Write" for these two buckets only.
5. In the Pages project bind the buckets as `CATALOGUE` and `REPORTS`, add the secret
   `TURNSTILE_SECRET_KEY`, and set `VITE_STATIC_CATALOGUE_URL` (with
   `VITE_ENABLE_REPORTS` and `VITE_TURNSTILE_SITE_KEY` for the reports).

```json
[
  {
    "AllowedOrigins": ["https://bikemapy.cz", "https://www.bikemapy.cz"],
    "AllowedMethods": ["GET", "HEAD"],
    "AllowedHeaders": ["Range"],
    "ExposeHeaders": ["ETag", "Content-Range"],
    "MaxAgeSeconds": 86400
  }
]
```

Pages itself cannot hold the map tiles: it answers a Range request for an uncached file
with the whole file.

Then run these two on the API host, where the GPX volume is, from a timer every 15
minutes. They need `rclone` with a remote for the token (`no_check_bucket = true`, as it
may not create buckets) and a directory each that nothing else uses:

```sh
deploy/publish-static-catalogue.sh /srv/bikemapy/catalogue r2:bikemapy
deploy/collect-reports.sh /srv/bikemapy/reports r2:bikemapy-reports
```

The first exports the catalogue and uploads what changed: new files, then the pointers to
them, then it deletes what nothing names any more. An interrupted run changes nothing for
visitors or leaves files over, and the next one finishes it. It refuses an export with
less than 90 % of the routes or GPX files that are online; `ALLOW_FEWER=1` overrides it.
Watch the age of `/srv/bikemapy/catalogue/.published`, which every successful run
touches, changed or not. Without the second, the function stops taking reports at 200.

The site is rebuilt only for new code. Its Functions make the route pages and the sitemap
from the bucket.

The administration's first page shows when the catalogue last changed online and how the
last run ended. Its button "Publish now" puts a file `request` into `publish/` of this
checkout, which the backend container sees as `/app/publish`; start the first script when
it appears, for example from a systemd path unit with `PathExists=`.

The API then only serves the administration and the export. Leave it public for two weeks:
until then the previous deployment in Pages is the way back. After that close it to
everyone but the owner and set `BIKEMAPY_API_RS=false` and `BIKEMAPY_API_RS_ROUTES=false`;
Django answers everything api-rs does, so either way back works without it too.

To take a route down, hide it in the administration. Its page is gone with the next run
(at most 15 minutes, or "Publish now"); the caches of its map line, detail and
GPX follow within 30 minutes.

## Host setup

The API runs on one host behind Cloudflare Tunnel: `cloudflared` forwards the
API hostname to Nginx on `127.0.0.1:8080`, Nginx proxies to Django, and
Django enforces HTTPS, HSTS and secure cookies using the forwarded scheme.
Do not expose the Nginx listener directly.

When `cloudflared` and its reverse proxy run on another host, set
`PROXY_BIND` to this host's LAN address and allow only that host to reach
`PROXY_PORT`. Docker publishes ports past the `INPUT` chain, so the rule
belongs in `DOCKER-USER`. The front proxy must pass Cloudflare's
`CF-Connecting-IP` through unchanged and send `X-Forwarded-Proto: https`.

Create `deploy/.env.production` from `.env.example` (`chmod 600`) and
replace every placeholder. Production refuses to start
with a weak or default `DJANGO_SECRET_KEY`, with `DJANGO_DEBUG` unset or
true, or with weakened cookie and HTTPS settings. Keep `backend` in
`DJANGO_ALLOWED_HOSTS`; the internal health check uses it. For client IPs
behind the tunnel, set `REPORT_CLIENT_IP_MODE=cloudflare` and trust only the
Nginx address: `REPORT_TRUSTED_PROXY_CIDRS=172.30.0.2/32`.

The production Compose file needs Docker Compose 2.17 or newer. All services
use `restart: unless-stopped`; the backend, worker and beat run under
Docker's init and check `migrate --check` before starting. The worker forks
`CELERY_WORKER_CONCURRENCY` processes (default 2), and gunicorn runs
`WEB_WORKERS` (default 3) and ends a request after `GUNICORN_TIMEOUT` seconds
(default 110, under Nginx's 120). PostgreSQL cancels a web query after
`WEB_STATEMENT_TIMEOUT_MS` (default 15000), so a few slow ones cannot hold every
worker; commands run with `compose exec` have no such limit. Every service has a memory limit, so one cannot
take a small host's memory from PostgreSQL: `BACKEND_MEM_LIMIT`, `DB_MEM_LIMIT`
and `WORKER_MEM_LIMIT` (768m each; the backend's includes the scheduled tasks
lean mode runs in it), fixed ones for Nginx, Redis and beat, and 512m for
api-rs. PostgreSQL, Redis and Nginx are pinned by digest, since a release pulls
before it restarts; Dependabot proposes new digests.

Redis 8 reads the volume of 7.4, but 7.4 cannot read it back. To return to an older release in
full mode, delete the volume `bikemapy_redis_data` first: it holds only the queue and the cache.

## Release

```sh
export COMPOSE=./deploy/compose.sh
export BACKUP_ID="$(date -u +%Y%m%dT%H%M%SZ)" BACKUP_DIR="$PWD/backup"

# Back up while the previous image is still selected.
unset BIKEMAPY_BACKEND_IMAGE
BACKUP_DIR="$BACKUP_DIR" BACKUP_ID="$BACKUP_ID" COMPOSE="$COMPOSE" ./deploy/backup.sh

export BIKEMAPY_BACKEND_IMAGE="ghcr.io/diamond447/bikemapy-backend@sha256:<digest>"
# With BIKEMAPY_API_RS=true, also the api-rs image built from the same commit.
export BIKEMAPY_API_RS_IMAGE="ghcr.io/diamond447/bikemapy-api-rs@sha256:<digest>"
$COMPOSE pull backend worker beat api-rs
$COMPOSE stop backend worker beat proxy
$COMPOSE run --rm --no-deps backend python backend/manage.py migrate --noinput
./deploy/create-api-rs-reader.sh   # grants for tables the migration created
$COMPOSE up -d backend worker beat api-rs proxy
curl --fail https://api.example.invalid/health/ready/
```

Record both digests, the backup ID and the migration output. Run migrations
and other maintenance commands with `run --rm --no-deps`, never with `up`.
Without `BIKEMAPY_API_RS`, leave `api-rs` and the reader script out. If
api-rs cannot read the migrated schema, it answers `503` and Nginx sends those
reads to Django.

## Rollback

Releases are expand/contract: a release that removes code keeps its tables,
so the previous image still starts against the migrated database. For an
application failure, select the previous digests (backend and api-rs, from the
same commit) and run
`$COMPOSE pull backend worker beat api-rs && $COMPOSE up -d backend worker beat api-rs proxy`.
If data must be restored, use `deploy/restore.sh` (below) with the previous
image selected. CI rehearses the backend image rollback on every pull request;
the previous api-rs image is not rehearsed, but whatever it cannot read falls
back to Django.

## Lean mode

A home server that only serves the catalogue can run without Redis and Celery.
Set `BIKEMAPY_LEAN=true` in `deploy/.env.production`; `deploy/compose.sh`, which
the commands above and the backup scripts use, then adds
`deploy/compose.lean.yml` (Docker Compose 2.24.4 or newer). Only `db`,
`backend` and `proxy` start, and the admin index shows the active mode.

In lean mode tasks run inline in the request that triggers them, and the
cache used for throttles, report limits and viewport epochs is the
`bikemapy_cache` table in PostgreSQL. Its increments are not atomic, so
simultaneous reports can slightly exceed the report limit. There is no beat:
install [`maintenance.cron.example`](../deploy/maintenance.cron.example), which
runs `manage.py run_periodic_tasks` hourly and with `--with-crawl` once a day.
Use the full topology for heavy ingestion, because a crawl then runs inside
the cron process. To serve the catalogue without crawling, set
`CRAWLER_ENABLED=false`: the crawl leaves the beat schedule, `--with-crawl`
skips it, and `/health/crawler/` answers `disabled` with status 200 instead of
failing after 36 hours. Keep the hourly line, which finishes queued
extractions, cleans up and imports the forum threads the owner adds on the
Pipeline page of the admin (`/admin/pipeline/`); that works without the crawl.

Switching a running host to lean mode: stop and remove `worker`, `beat` and
`redis` first, since Compose leaves running containers of services that became
profile-gated, then set the flag and run `$COMPOSE up -d`. In the release and
rollback commands, list `backend proxy` instead of `backend worker beat proxy`.
To go back, remove the flag and run `$COMPOSE up -d`.

## Rust read API (optional)

`BIKEMAPY_API_RS=true` and an immutable `BIKEMAPY_API_RS_IMAGE` make
`deploy/compose.sh` add `deploy/compose.api-rs.yml`: the Rust implementation of
every public read endpoint (viewport, list, threads, detail, geometry, GPX
downloads, API root), reading the same database and the GPX volume read-only.
It publishes on `127.0.0.1:${API_RS_PORT:-8081}`. `BIKEMAPY_API_RS_ROUTES=true`
adds `deploy/compose.api-rs-routes.yml`, which routes those reads through Nginx
with a per-client rate limit and falls back to Django when api-rs answers
`501` (a request it does not answer exactly as Django would), `503` (a database
error or a request over `API_RS_REQUEST_TIMEOUT_MS`), `405`, or does not answer
within 12 seconds. Writes, the admin, accounts and `/health/crawler/` always
stay on Django. See [`api-rs/README.md`](../api-rs/README.md).

api-rs gets only the variables it reads (`deploy/compose.api-rs.yml`), never
Django's secrets, and connects as a read-only role with `SELECT` on the
catalogue tables alone (not users, sessions, reports or OAuth secrets), never
as the owner, which the PostGIS image makes a superuser. Set
`API_RS_POSTGRES_USER` (e.g. `bikemapy_reader`) and `API_RS_POSTGRES_PASSWORD`
(`openssl rand -base64 32`); Compose refuses to start api-rs without them.
`deploy/create-api-rs-reader.sh` creates the role and its grants. Grants go
with their tables, so run it after every migration (the release above does)
and `deploy/restore.sh` runs it after a restore; a missing grant makes api-rs
answer `503`, which falls back to Django. The script refuses a role it did not
create, and sends PostgreSQL a SCRAM verifier, never the password itself.

Nginx limits each client (`CF-Connecting-IP`; an IPv6 client by its /64, since
one connection usually holds a whole /64) on these routes to 2 requests/s
with a burst of 60 (Django's anonymous throttle is 120/minute) and 8 requests
in flight, answering `429` with `{"detail":"Request was throttled."}` and
`Retry-After: 1`. It reads api-rs answers into its buffers (spilling to a
temporary file up to 64 MB), so a slow client never holds api-rs, which runs
with a 10-connection pool and a 512 MB memory limit.

The Nginx access log records `upstream` (`api-rs` or `django`, from
`X-BikeMapy-Upstream`), `upstream_status` (each upstream tried: `503 : 200`
is a fallback; `502`, `503` or `504` first means api-rs failed, `501` or `405` a
request left to Django on purpose) and `upstream_time`. Only a fallback logs `"upstream":"django"`
(reads Nginx always sends to Django log an empty `upstream`), so count them
with `$COMPOSE logs --since 1h proxy | grep -c '"upstream":"django"'`. GPX
downloads handed to Nginx log an empty `upstream` too.

### Switching reads to api-rs

Where a configuration tool writes `deploy/.env.production` (and runs the
release), make the changes below in its inventory, not in the file, or its
next run undoes them.

1. Run a release (above) that contains the routes overlay, with
   `BIKEMAPY_API_RS=true`, `BIKEMAPY_API_RS_IMAGE` pinned to the api-rs image of
   the same commit, the reader credentials set and `BIKEMAPY_API_RS_ROUTES=false`.
   Start the database and create the role before api-rs, which cannot connect
   without it: `$COMPOSE up -d --wait db && ./deploy/create-api-rs-reader.sh`.
   Check `$COMPOSE ps api-rs` reports healthy.
2. Compare both sides on the server, while Nginx still sends every read to
   Django. The script reads `PUBLIC_HOST`, `PROXY_BIND` and `PROXY_PORT` from
   the env file:

   ```sh
   python3 scripts/compare_read_apis.py --env-file deploy/.env.production
   ```

   It must end with `0 different` (exit code 0). Requests api-rs leaves to
   Django on purpose (`501`) are listed apart and do not count.
3. Set `BIKEMAPY_API_RS_ROUTES=true` and run `$COMPOSE up -d api-rs proxy`.
4. Check that reads now come from api-rs and GPX downloads still work:

   ```sh
   env=deploy/.env.production
   setting() { sed -n "s/^$1=//p" "$env" | tail -n 1; }
   curl -sI -H "Host: $(setting PUBLIC_HOST)" \
     "http://$(setting PROXY_BIND):$(setting PROXY_PORT)/api/v1/routes/" \
     | grep -i x-bikemapy-upstream          # api-rs
   ```

   and download one GPX from the site. Watch `$COMPOSE logs -f api-rs proxy`
   for `5xx` answers and count fallbacks (above) for a while.
5. Once reads have run on api-rs for a few quiet days, Django only serves the
   admin, writes and fallbacks: lower `WEB_WORKERS` to 2 and run
   `$COMPOSE up -d backend`. Keep two, since fallbacks land on Django when
   api-rs is down, and one gunicorn worker would then queue every read.

To roll back, set `BIKEMAPY_API_RS_ROUTES=false` and run `$COMPOSE up -d proxy`
(and restore `WEB_WORKERS` first if it was lowered). To remove api-rs, also stop
and remove the `api-rs` service and unset `BIKEMAPY_API_RS`.

## Route snapshot

The map draws its route lines from `/snapshot/` (see the architecture notes).
With Celery, beat rebuilds it every five minutes. In lean mode,
`run_periodic_tasks` leaves it out: add the `2-59/5` line of
[`maintenance.cron.example`](../deploy/maintenance.cron.example)
(`deploy/build-route-snapshot.sh`), off the minutes of the backup and the
hourly tasks. The script skips a run while a restore has the backend stopped,
also when the restore stops it mid-build. The first run after a release builds the snapshot; until
then `/snapshot/current.json` answers 404 and the map uses the viewport API.
Build it at once with:

```sh
$COMPOSE exec -T backend python backend/manage.py build_route_snapshot
```

`--force` rebuilds even when no route changed. Identical content keeps the same
version and URL. The snapshot lives in the `route_snapshot` volume, outside
`gpx_data`, so backups leave it out and a restore needs only one more run.

Behind Cloudflare, let the edge cache it by adding the path to the cache rule
of the API host:

```text
(http.host eq "<api host>" and http.request.method eq "GET" and
 starts_with(http.request.uri.path, "/snapshot/"))
```

with Edge TTL "Use cache-control header if present, bypass cache if not".
Versioned files then come from the edge for a day and `current.json` for a
minute. Answers without `Cache-Control`, such as a 404, are not cached. After
an urgent removal, purge `/snapshot/` in Cloudflare once the next build is out
(see the [removal policy](removal-policy.md)).

## Health checks

| Endpoint | Meaning |
| --- | --- |
| `/health/live/` | The web process answers. |
| `/health/ready/` | PostgreSQL and the cache (Redis, or PostgreSQL in lean mode) respond. |
| `/health/crawler/` | The incremental crawl succeeded within `CRAWLER_FRESHNESS_MAX_AGE` (36 h), or `disabled` when `CRAWLER_ENABLED=false`. |

Check them from outside the host and alert after two consecutive failures.
If a service stays unhealthy, inspect `$COMPOSE ps` and `$COMPOSE logs`, then
run `$COMPOSE up -d` and the readiness check again.

## Backups and restore

`deploy/backup.sh`, run daily, writes a PostgreSQL dump, a GPX volume archive
and a SHA-256 manifest to `BACKUP_DIR` while the site keeps running.
Run `deploy/check-backup-freshness.sh` hourly to catch a silent failure, and
`deploy/retention.sh` to keep the newest 30 snapshots on the host.

`deploy/pull-backups.sh` copies the snapshots to a laptop over a read-only
SSH account and encrypts them with `age`; the laptop keeps the newest 90. The
account and forced-command examples are in `deploy/*.example`.

`deploy/restore.sh BACKUP_ID` verifies the manifest, saves the current
database and GPX volume, restores both and starts the services. The database is
created anew, so a backup from before a release goes back even when the release
added tables; select the image of that time first. If a step fails it rolls back and leaves the writers stopped. Verify `/health/ready/`
and a route read before reopening traffic. `deploy/restore-drill.sh BACKUP_ID`
restores a snapshot into disposable containers without touching production;
CI runs it every week.

## Logs and errors

Django and Celery log JSON lines to stdout with secrets and IP addresses
redacted; Docker rotates them at 10 MiB (14 files in production).

## Upgrading a host to the proxy address pool

Releases from November 2026 give the `proxy` network a dynamic address range
(`172.30.0.128/25`), so one-off `run --rm backend` containers no longer collide
with the backend. Compose recreates the network on the next `up`, but
reattaches the running proxy without its fixed address. Once, after that
`up`, run `$COMPOSE up -d --force-recreate proxy` and check that
`docker inspect` shows the proxy at `172.30.0.2` on `bikemapy_proxy`: Django
trusts the client IP only from that address.

## Upgrading a catalogue imported before mapy-gpx-exporter 0.2.5

Older exporters returned Mapy.com's default route for a link that shares another
alternative, and 0 m everywhere for a track saved without elevations. Once, after
a fresh backup and not over the nightly one, run in the backend container (in
`tmux`: a dropped SSH connection ends the output)

```bash
python backend/manage.py repair_catalogue --reimport-flat --reimport-variants
```

It asks Mapy.com about each link, about a second each (half an hour to 45 minutes
for 1,900 links), and only queues the imports. The `reconcile_extractions` task then downloads up to 100 per run: in
lean mode hourly, or at once with `manage.py run_periodic_tasks`, repeated until
the admin shows no queued extraction attempt. A route stays public with its old
track until its import succeeds, and also when it fails. An interrupted run keeps
what it queued; run it again, which asks about all links from the start. Run
`merge_waiting_duplicates` only when the queue is empty.

## Upgrading a host that ran the game

`accounts.0030` drops the retired game tables. After it has run:

1. Run `manage.py remove_stale_contenttypes --include-stale-apps`.
2. Delete former player users (everyone except the owner listed in
   `GITHUB_OWNER_IDS`).
3. Remove the `activity_upload_data` volume, any `bikemapy-restore-upload-*`
   volumes and `media/private/activity_uploads` in the GPX volume.

Purge leftover game tasks from Redis with `celery -A config purge` if the
worker logs unknown `bikemapy.accounts.*` messages.
