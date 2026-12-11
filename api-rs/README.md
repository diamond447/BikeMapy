# api-rs: the public read API in Rust

A second implementation of BikeMapy's public read endpoints, served beside the
Django backend. Django still owns the database schema (migrations), the admin,
ingestion and every write; this process only reads PostgreSQL/PostGIS.

```
             ┌─ public GETs under /api/v1/ ──────────→ api-rs (axum + sqlx) ─┬─ PostgreSQL/PostGIS
nginx ───────┤                                                             └─ GPX volume (read-only)
             └─ everything else, and 501s ──────→ Django (admin, writes) ──── both
```

## Status

| Endpoint | State |
| --- | --- |
| `GET /api/v1/routes/viewport/`, route lines with every `filter_routes` filter | ported, parity-tested |
| viewport heatmap zooms | answers 501, served by Django |
| `GET /api/v1/routes/threads/`, thread groups with filters, `near` and pages | ported, parity-tested |
| `GET /api/v1/routes/`, the list with filters, search rank, `near` and pages | ported, parity-tested |
| `GET /api/v1/routes/<id>/` and `/routes/by-slug/<slug>/`, the detail with `include=geometry` | ported, parity-tested |
| `GET /api/v1/routes/<id>/geometry/`, the selected route's full geometry | ported, parity-tested |
| `GET /api/v1/routes/<id>/gpx/`, X-Accel-Redirect or the file itself | ported, parity-tested |
| `GET /api/v1/`, the API root | ported, byte for byte |
| `/health/live/`, `/health/ready/` | ported |
| writes (`POST` reports, analytics events), admin, accounts, `/health/crawler/` | stay on Django |
| container image, Compose service | opt-in |
| Nginx routing with Django fallback and rate limit | opt-in (`BIKEMAPY_API_RS_ROUTES`) |

A request api-rs cannot answer exactly as Django would answers **501**, so
nginx passes it to Django (see below), which keeps answering it as it always
has:

- a route path Django's URL converters would not match (an uppercase UUID, a
  slug outside `[-a-zA-Z0-9_]`, a path that is not UTF-8);
- a `Host` outside `DJANGO_ALLOWED_HOSTS` (Django answers 400), checked as
  Django's `get_host()` does, with `X-Forwarded-Host` under
  `USE_X_FORWARDED_HOST` and the DEBUG defaults when the list is empty;
- a `format` parameter, or an `Accept` header that does not take
  `application/json` (or asks for `indent`, or, under DEBUG, for HTML), which
  DRF answers with another renderer or 406;
- more than 1000 query parameters (`DATA_UPLOAD_MAX_NUMBER_FIELDS`);
- numbers only Python reads (`1_000`, non-ASCII digits, a value too large for
  a float), numbers PostgreSQL's numeric overflows on (`1e-17000`), NUL
  characters, and searches over 200 characters;
- a path the router does not know, such as one nginx matched decoded
  (`/api/v1/%72outes/`).

OPTIONS (CORS preflights and DRF's metadata) and HEAD on the API root answer
405, which nginx also hands to Django.

Any database error, and any request that runs over `API_RS_REQUEST_TIMEOUT_MS`
(default 10 s; each statement is cut at `API_RS_STATEMENT_TIMEOUT_MS`, default
8 s), answers **503**, which nginx also hands to Django. So api-rs never
returns a `500` of its own; a broken api-rs costs Django capacity, not
answers. Its database sessions are read-only
(`default_transaction_read_only`).

Numbers, `page`, `page_size` and `near` are parsed as Python's `int()`,
`Decimal()` and `float()` parse them (surrounding whitespace, signs, `NaN`,
saturation of huge page sizes), so they give the same results and error
messages. JSON fields PostgreSQL builds are compacted to the bytes DRF's
renderer writes, U+2028 and U+2029 are escaped as DRF escapes them, and
coordinates and thread bounds are written as Python writes floats (`16.0`,
`1e-05`; whole numbers stay integers in the viewport, as Django parses them),
so the `ETag` of a response is the same on both sides.

Filters follow `filter_routes` in `backend/apps/api/views_routes.py`: the same
SQL expressions (so the full-text and trigram indexes of migration 0005 serve
both), the same aliases (`min_distance`, `distance_min`, ...), and the same
error messages in the same order. `year` counts a post's calendar year in
`Europe/Prague`, Django's `TIME_ZONE`; change `TIME_ZONE` in `filters.rs` with
it. The same zone is the session time zone, so timestamps render as DRF renders
them.

Thread groups that tie on their sort key (latest update, or distance with
`near`) keep route id order; Django keeps whatever order PostgreSQL returned.
The `next`/`previous` links are built from `Host` and `X-Forwarded-Proto`
(and `X-Forwarded-Host` with `USE_X_FORWARDED_HOST`), as Django builds them.

GPX downloads apply Django's checks (approved version, a storage key that is
relative and without `..`, a file that exists under `DJANGO_MEDIA_ROOT`). With
`GPX_INTERNAL_REDIRECT=true` they hand the file to nginx's internal
`/_protected_gpx/` location, as Django does; otherwise they send it.

Every response carries the headers Django's `SecurityMiddleware` and
`XFrameOptionsMiddleware` add with the settings.py values: `nosniff`,
`Referrer-Policy` and `Cross-Origin-Opener-Policy` `same-origin`,
`X-Frame-Options: DENY`, and HSTS on HTTPS requests unless `DJANGO_DEBUG`.

## Build and run

```sh
cd api-rs
cargo build --release              # target/release/bikemapy-api, ~4 MB
POSTGRES_HOST=localhost POSTGRES_PASSWORD=... ./target/release/bikemapy-api
```

Configuration uses the backend's variable names, so both can read
`deploy/.env.production`: `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`,
`POSTGRES_USER`, `POSTGRES_PASSWORD` (or one `DATABASE_URL`),
`CORS_ALLOWED_ORIGINS`, `READ_ONLY_PREVIEW_ORIGIN_REGEX`, the `SPATIAL_*`
limits, `USE_X_FORWARDED_HOST`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS`,
`DJANGO_MEDIA_ROOT` (default `/app/storage/media`) and `GPX_INTERNAL_REDIRECT`.
Its own: `API_RS_BIND` (default `0.0.0.0:8001`), `API_RS_DB_MAX_CONNECTIONS`
(default 10), `API_RS_STATEMENT_TIMEOUT_MS` (default 8000),
`API_RS_REQUEST_TIMEOUT_MS` (default 10000) and `API_RS_LOG` (default `info`).
A blank number counts as unset. In production, `deploy/compose.api-rs.yml`
passes only these, and `API_RS_POSTGRES_USER`/`API_RS_POSTGRES_PASSWORD` as
`POSTGRES_USER`/`POSTGRES_PASSWORD`: a read-only role with `SELECT` on the
catalogue tables (`deploy/api-rs-reader.sql`), which the parity tests run as
too, so a table read without a grant fails them.

## Parity with Django

`backend/apps/api/tests/test_rust_parity.py` starts the binary against the
pytest database, sends the same requests to both implementations and compares
status, the exact body bytes, `Content-Type`, `Cache-Control` and `ETag` (GPX:
the bytes and download headers; security headers as in production), including
error responses, CORS preflights and the 501/503 cases above. CI runs it in the
"Rust read API" job on every change to `api-rs/` or the backend, and fails
when those tests would be skipped, so a Django migration that breaks a query
here fails the pull request.

```sh
cargo build --manifest-path api-rs/Cargo.toml
BIKEMAPY_API_RS_BIN=$PWD/api-rs/target/debug/bikemapy-api uv run pytest -m rust_parity --no-cov
```

## First measurement

Local, 1500 synthetic routes with 400-point lines, uncached, median of 15.
Django was called in-process; api-rs over HTTP.

| Viewport | Routes | JSON | Django | api-rs |
| --- | --- | --- | --- | --- |
| zoom 8, all of Czechia | 1500 | 8.3 MB | 988 ms | 138 ms |
| zoom 10 | 131 | 871 kB | 98 ms | 17 ms |
| zoom 12 | 7 | 54 kB | 16 ms | 1 ms |

The process used 8 MB of memory idle and 42 MB after those requests, against
roughly 110 MB per gunicorn worker.

## Running on the server

`docker/api-rs.Dockerfile` builds a distroless image (non-root, no shell) with
the release binary; the "api-rs image" workflow publishes it as
`ghcr.io/diamond447/bikemapy-api-rs:sha-<commit>` after CI passes on main and
smoke-tests it on pull requests. The container's health check is
`bikemapy-api healthcheck`, which asks `/health/ready/`.

`deploy/compose.api-rs.yml` adds it to the production stack. `deploy/compose.sh`
includes it when `deploy/.env.production` sets:

```sh
BIKEMAPY_API_RS=true
BIKEMAPY_API_RS_IMAGE=ghcr.io/diamond447/bikemapy-api-rs:sha-...@sha256:...
```

It runs read-only, without capabilities, depends only on `db`, mounts the GPX
volume read-only and works in lean mode too. It publishes on
`127.0.0.1:${API_RS_PORT:-8081}` so the host can compare it with Django; Nginx
routes to it only with `BIKEMAPY_API_RS_ROUTES=true` (below). A restore stops it with
the other database clients.

## Routing traffic to it

`BIKEMAPY_API_RS_ROUTES=true` makes `deploy/compose.sh` add
`deploy/compose.api-rs-routes.yml`, which mounts `deploy/nginx-api-rs.conf` into
Nginx. That file sends every public read to it: the API root, the list,
`viewport/`, `threads/`, `<id>/`, `<id>/geometry/`, `<id>/gpx/` and
`by-slug/<slug>/` under `/api/v1/routes/`. Everything else under `/api/`
(reports, analytics events, the schema) stays on Django.

- `501` (not answered as Django would, above), `503` (a database error or
  timeout), `405` (another method), or api-rs unreachable or silent for 12 s
  (`502`, `504`) falls back to Django in the same request; `400`, `404`, `429`
  and `500` pass through.
- A GPX download's `X-Accel-Redirect` goes to the internal `/_protected_gpx/`
  location, as Django's does.
- A per-client limit of 2 requests/s with a burst of 60 and 8 in flight,
  keyed by `CF-Connecting-IP`, answers `429` with a JSON `detail` and
  `Retry-After`. Django keeps its own throttle for everything else.
- Raw `"`, `<`, `>` or bytes outside ASCII in the request line, which the HTTP
  parser of api-rs refuses, go to Django.
- Nginx buffers api-rs answers, so slow clients do not hold api-rs.
- Nginx resolves `api-rs` per request through Docker's DNS, so it starts and
  serves without api-rs; the proxy does not depend on it.
- `X-BikeMapy-Upstream: api-rs` or `django` tells which side answered; the
  access log records it with `upstream_status` (`503 : 200` is a fallback) and
  `upstream_time`.

`backend/apps/api/tests/test_rust_parity.py` also runs the production Nginx
config in front of the real binary and a live Django, and
`scripts/compare_read_apis.py` compares the two on the server. The switch and
its rollback are in [`docs/deployment.md`](../docs/deployment.md#switching-reads-to-api-rs):
in short, `BIKEMAPY_API_RS_ROUTES=true` and `./deploy/compose.sh up -d api-rs
proxy`; back with `false` and `./deploy/compose.sh up -d proxy`.
