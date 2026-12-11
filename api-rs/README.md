# api-rs: the public read API in Rust

A second implementation of BikeMapy's public read endpoints, served beside the
Django backend. Django still owns the database schema (migrations), the admin,
ingestion and every write; this process only reads PostgreSQL/PostGIS.

```
             ┌─ GET /api/v1/routes/viewport/ ─→ api-rs (axum + sqlx)  ─┐
nginx ───────┤                                                         ├─ PostgreSQL/PostGIS
             └─ everything else, and 501s ─────→ Django (admin, writes) ┘
```

## Status

| Endpoint | State |
| --- | --- |
| `GET /api/v1/routes/viewport/`, route lines with every `filter_routes` filter | ported, parity-tested |
| viewport heatmap zooms | answers 501, served by Django |
| threads, list, detail, GPX download, categories | not yet |
| `/health/live/`, `/health/ready/` | ported |
| container image, Compose service | opt-in, not routed by nginx |

A request this port does not serve yet answers **501**, so nginx can pass it to
Django (see below) and endpoints move over one at a time.

Filters follow `filter_routes` in `backend/apps/api/views_routes.py`: the same
SQL expressions (so the full-text and trigram indexes of migration 0005 serve
both), the same aliases (`min_distance`, `distance_min`, ...), and the same
error messages in the same order. `year` counts a post's calendar year in
`Europe/Prague`, Django's `TIME_ZONE`; change `TIME_ZONE` in `viewport.rs` with
it.

## Build and run

```sh
cd api-rs
cargo build --release              # target/release/bikemapy-api, ~4 MB
POSTGRES_HOST=localhost POSTGRES_PASSWORD=... ./target/release/bikemapy-api
```

Configuration uses the backend's variable names, so both can read
`deploy/.env.production`: `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`,
`POSTGRES_USER`, `POSTGRES_PASSWORD` (or one `DATABASE_URL`),
`CORS_ALLOWED_ORIGINS`, `READ_ONLY_PREVIEW_ORIGIN_REGEX` and the `SPATIAL_*`
limits. Its own: `API_RS_BIND` (default `0.0.0.0:8001`),
`API_RS_DB_MAX_CONNECTIONS` (default 5) and `API_RS_LOG` (default `info`).

## Parity with Django

`backend/apps/api/tests/test_rust_parity.py` starts the binary against the
pytest database, sends the same requests to both implementations and compares
status, JSON and `Cache-Control`, including error responses. CI runs it in the
"Rust read API" job on every change to `api-rs/` or the backend, so a Django
migration that breaks a query here fails the pull request.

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

It runs read-only, without capabilities, depends only on `db` and works in lean
mode too. It publishes on `127.0.0.1:${API_RS_PORT:-8081}` so the host can
compare it with Django; nginx does not route to it yet. A restore stops it with
the other database clients.

## Cutting over, one endpoint at a time

The plan once measurements on the server look right:

```nginx
location = /api/v1/routes/viewport/ {
    proxy_pass http://api-rs:8001;
    proxy_intercept_errors on;
    error_page 501 = @django;     # filters and heatmap stay on Django
}
location @django { proxy_pass http://backend:8000; }
```

Rolling back is removing that block. Before the switch the Rust side still
needs the anonymous rate limit (DRF's `API_ANON_RATE`, or `limit_req` in
nginx).
