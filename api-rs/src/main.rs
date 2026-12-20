//! BikeMapy public read API in Rust.
//!
//! It reads the PostgreSQL/PostGIS database the Django backend owns and never
//! writes to it. Django keeps the schema, the admin, ingestion and every write.

mod config;
mod filters;
mod gpx;
mod healthcheck;
mod hosts;
mod list;
mod pagination;
mod params;
mod selected;
mod summary;
mod threads;
mod viewport;

use std::sync::Arc;

use axum::extract::rejection::PathRejection;
use axum::extract::{Path, RawQuery, State};
use axum::http::{HeaderMap, HeaderValue, Method, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use serde_json::json;
use sha2::{Digest, Sha256};
use sqlx::PgPool;
use sqlx::postgres::PgPoolOptions;
use tower_http::cors::{AllowOrigin, CorsLayer};

use config::{Config, Spatial};
use params::{Failure, Rejection};

struct AppState {
    pool: PgPool,
    spatial: Spatial,
    /// Django's `USE_X_FORWARDED_HOST`, for the absolute pagination links.
    forwarded_host: bool,
    gpx: gpx::Storage,
    /// Django's `DEBUG`: no HSTS.
    debug: bool,
    request_timeout: std::time::Duration,
    allowed_hosts: Vec<String>,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    if std::env::args().nth(1).as_deref() == Some("healthcheck") {
        std::process::exit(healthcheck::run());
    }
    serve()
}

#[tokio::main]
async fn serve() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt()
        // Plain text in container logs; colours only on a terminal.
        .with_ansi(std::io::IsTerminal::is_terminal(&std::io::stdout()))
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_env("API_RS_LOG")
                .unwrap_or_else(|_| "info".into()),
        )
        .init();
    let config = Config::from_env()?;
    let statement_timeout_ms = config.statement_timeout_ms;
    // Connect lazily so the process starts (and reports unready) before the database.
    let pool = PgPoolOptions::new()
        .max_connections(config.max_connections)
        // Fail a request (and readiness) quickly instead of queueing for 30 s.
        .acquire_timeout(std::time::Duration::from_secs(2))
        .after_connect(move |connection, _| {
            let settings = session_settings(statement_timeout_ms);
            Box::pin(async move {
                for setting in settings {
                    sqlx::Executor::execute(&mut *connection, setting.as_str()).await?;
                }
                Ok(())
            })
        })
        .connect_lazy_with(config.database.clone());
    let cors = cors_layer(&config);
    let state = Arc::new(AppState {
        pool,
        spatial: config.spatial.clone(),
        forwarded_host: config.forwarded_host,
        gpx: config.gpx.clone(),
        debug: config.debug,
        request_timeout: config.request_timeout,
        allowed_hosts: config.allowed_hosts.clone(),
    });
    let app = Router::new()
        .route(
            "/health/live/",
            get(|| async { Json(json!({"status": "live"})) }),
        )
        .route("/health/ready/", get(ready))
        .route("/api/v1/", get(api_root))
        .route("/api/v1/routes/viewport/", get(viewport_view))
        .route(LIST_PATH, get(list_view))
        .route(THREADS_PATH, get(threads_view))
        .route("/api/v1/routes/{route_id}/", get(detail_by_id))
        .route("/api/v1/routes/by-slug/{slug}/", get(detail_by_slug))
        .route("/api/v1/routes/{route_id}/geometry/", get(geometry_view))
        .route("/api/v1/routes/{route_id}/gpx/", get(gpx_view))
        // nginx matches its location on the decoded path but passes the raw
        // one (`/api/v1/%72outes/`), which only Django resolves.
        .fallback(|| async { outside_patterns() })
        .layer(axum::middleware::from_fn_with_state(
            Arc::clone(&state),
            request_timeout,
        ))
        .layer(axum::middleware::from_fn_with_state(
            Arc::clone(&state),
            django_only,
        ))
        .layer(cors)
        .layer(axum::middleware::from_fn(methods_left_to_django))
        .layer(axum::middleware::from_fn_with_state(
            Arc::clone(&state),
            security_headers,
        ))
        .with_state(state);
    let listener = tokio::net::TcpListener::bind(config.bind).await?;
    tracing::info!("listening on {}", config.bind);
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown())
        .await?;
    Ok(())
}

/// OPTIONS (DRF's metadata, django-cors-headers' preflight answer) and HEAD on
/// the API root (`require_GET`) answer 405, so nginx hands them to Django.
async fn methods_left_to_django(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let method = request.method();
    if method == Method::OPTIONS || (method == Method::HEAD && request.uri().path() == "/api/v1/") {
        return StatusCode::METHOD_NOT_ALLOWED.into_response();
    }
    next.run(request).await
}

/// Requests Django answers in a way api-rs does not reproduce get 501, so nginx
/// hands them to Django: another host (`DisallowedHost`, 400), DRF's format
/// negotiation (`?format=`, an `Accept` without JSON or with `indent`, the
/// browsable API in DEBUG) and more query fields than
/// `DATA_UPLOAD_MAX_NUMBER_FIELDS`.
async fn django_only(
    State(state): State<Arc<AppState>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let headers = request.headers();
    let query = request.uri().query().unwrap_or_default();
    let probe = request.uri().path().starts_with("/health/");
    let host = hosts::raw_host(headers, state.forwarded_host);
    if !probe && !hosts::allowed(host, &state.allowed_hosts, state.debug) {
        return rejected(Rejection::NotImplemented("requests for other hosts"));
    }
    let negotiated = query_pairs(query).iter().any(|(key, _)| key == "format")
        || headers
            .get_all(header::ACCEPT)
            .iter()
            .any(|accept| !json_accepted(accept.to_str().unwrap_or("?"), state.debug));
    if !probe && negotiated {
        return rejected(Rejection::NotImplemented("other formats"));
    }
    if query.split('&').count() > 1000 {
        return rejected(Rejection::NotImplemented("this many query fields"));
    }
    // PostgreSQL refuses NUL in text, so Django fails on it; api-rs leaves that
    // to Django rather than send the query.
    if query.to_ascii_lowercase().contains("%00") {
        return rejected(Rejection::NotImplemented("NUL characters"));
    }
    next.run(request).await
}

/// Whether DRF's negotiation over `JSONRenderer` answers this `Accept` with
/// plain JSON.
fn json_accepted(accept: &str, debug: bool) -> bool {
    let items: Vec<&str> = accept.split(',').map(str::trim).collect();
    let media = |item: &&str| {
        item.split(';')
            .next()
            .unwrap_or_default()
            .trim()
            .to_ascii_lowercase()
    };
    let json = items.iter().any(|item| {
        matches!(
            media(item).as_str(),
            "*/*" | "application/*" | "application/json"
        )
    });
    let indented = items.iter().any(|item| item.contains("indent"));
    // In DEBUG the browsable API answers browsers.
    let html = debug && items.iter().any(|item| media(item) == "text/html");
    json && !indented && !html
}

/// Run on every new database connection.
fn session_settings(statement_timeout_ms: u64) -> [String; 4] {
    [
        // DRF renders timestamps in Django's TIME_ZONE; PostgreSQL formats them.
        // (A startup option loses to the `TimeZone=UTC` sqlx sends.)
        format!("SET TIME ZONE '{}'", filters::TIME_ZONE),
        // A slow query ends here, and the request falls back to Django.
        format!("SET statement_timeout = {statement_timeout_ms}"),
        // sqlx prepares statements; plan each with its parameters, as Django's
        // client-side binding does, instead of a generic plan after five runs.
        "SET plan_cache_mode = force_custom_plan".to_owned(),
        // This process never writes.
        "SET default_transaction_read_only = on".to_owned(),
    ]
}

async fn shutdown() {
    let interrupt = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut signal) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            signal.recv().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    tokio::select! { () = interrupt => {}, () = terminate => {} }
}

/// django-cors-headers with `CORS_ALLOWED_ORIGINS` and the preview regex; the
/// public API is read without credentials. Preflights never get here: Django
/// answers every OPTIONS (`methods_left_to_django`).
fn cors_layer(config: &Config) -> CorsLayer {
    let origins: Vec<(String, String)> = config
        .cors_origins
        .iter()
        .filter_map(|origin| split_origin(origin))
        .collect();
    let regex = config.cors_origin_regex.clone();
    CorsLayer::new()
        .vary([header::ORIGIN])
        .allow_origin(AllowOrigin::predicate(move |origin: &HeaderValue, _| {
            origin.to_str().is_ok_and(|origin| {
                split_origin(origin).is_some_and(|split| origins.contains(&split))
                    || regex.as_ref().is_some_and(|regex| regex.is_match(origin))
            })
        }))
}

/// The scheme (lowercased) and netloc `urlsplit()` finds, which
/// django-cors-headers compares with `CORS_ALLOWED_ORIGINS`.
fn split_origin(origin: &str) -> Option<(String, String)> {
    let (scheme, rest) = origin.split_once(':')?;
    let valid = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.'));
    if !valid {
        return None;
    }
    let netloc = rest
        .strip_prefix("//")
        .map(|rest| rest.split(['/', '?', '#']).next().unwrap_or_default())
        .unwrap_or_default();
    Some((scheme.to_ascii_lowercase(), netloc.to_owned()))
}

/// What Django's `SecurityMiddleware` and `XFrameOptionsMiddleware` add, with
/// the settings.py values.
async fn security_headers(
    State(state): State<Arc<AppState>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    // `request.is_secure()` through `SECURE_PROXY_SSL_HEADER`.
    let secure = request
        .headers()
        .get("x-forwarded-proto")
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| value.split(',').next().unwrap_or_default().trim() == "https");
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    if secure && !state.debug {
        headers
            .entry(header::STRICT_TRANSPORT_SECURITY)
            .or_insert(HeaderValue::from_static(
                "max-age=31536000; includeSubDomains; preload",
            ));
    }
    for (name, value) in [
        (header::X_CONTENT_TYPE_OPTIONS, "nosniff"),
        (header::REFERRER_POLICY, "same-origin"),
        (
            header::HeaderName::from_static("cross-origin-opener-policy"),
            "same-origin",
        ),
        (header::X_FRAME_OPTIONS, "DENY"),
    ] {
        headers
            .entry(name)
            .or_insert(HeaderValue::from_static(value));
    }
    response
}

async fn ready(State(state): State<Arc<AppState>>) -> Response {
    match sqlx::query("SELECT 1").execute(&state.pool).await {
        Ok(_) => Json(json!({"status": "ready"})).into_response(),
        Err(error) => {
            tracing::warn!(%error, "database not ready");
            (
                StatusCode::SERVICE_UNAVAILABLE,
                Json(json!({"status": "unavailable"})),
            )
                .into_response()
        }
    }
}

const LIST_PATH: &str = "/api/v1/routes/";
const THREADS_PATH: &str = "/api/v1/routes/threads/";

/// The query string as Django's `QueryDict` reads it.
fn query_pairs(raw: &str) -> Vec<(String, String)> {
    form_urlencoded::parse(raw.as_bytes())
        .into_owned()
        .collect()
}

/// DRF's error responses: `{"detail": ...}` with the matching status.
fn rejected(rejection: Rejection) -> Response {
    let (status, detail) = match rejection {
        Rejection::BadRequest(detail) => (StatusCode::BAD_REQUEST, detail),
        Rejection::NotFound(detail) => (StatusCode::NOT_FOUND, detail.to_owned()),
        Rejection::NotImplemented(what) => (
            StatusCode::NOT_IMPLEMENTED,
            format!("{what} are served by the Django backend"),
        ),
    };
    (status, Json(json!({"detail": detail}))).into_response()
}

fn json_body(body: &impl serde::Serialize, headers: &HeaderMap, max_age: u32) -> Response {
    match serde_json::to_vec(body) {
        Ok(body) => cached_json(body, headers, max_age),
        Err(error) => unanswered(&error),
    }
}

async fn viewport_view(
    State(state): State<Arc<AppState>>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    let query = query_pairs(&raw.unwrap_or_default());
    let request = match viewport::parse(&query, &state.spatial) {
        Ok(request) => request,
        Err(rejection) => return rejected(rejection),
    };
    match viewport::query(&state.pool, &state.spatial, &request).await {
        Ok(body) => json_body(&body, &headers, state.spatial.http_max_age),
        Err(error) => unanswered(&error),
    }
}

async fn list_view(
    State(state): State<Arc<AppState>>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    let raw = raw.unwrap_or_default();
    let query = query_pairs(&raw);
    let request = match list::parse(&query) {
        Ok(request) => request,
        Err(rejection) => return rejected(rejection),
    };
    let base = pagination::absolute_base(&headers, LIST_PATH, state.forwarded_host);
    match list::query(&state.pool, &request, &query, &raw, &base).await {
        Ok(body) => json_body(&body, &headers, state.spatial.http_max_age),
        Err(Failure::Rejected(rejection)) => rejected(rejection),
        Err(Failure::Database(error)) => unanswered(&error),
    }
}

/// Django's `<uuid:...>` converter: lowercase, hyphenated.
fn django_uuid(text: &str) -> Option<uuid::Uuid> {
    let shape = text.len() == 36
        && text.char_indices().all(|(index, c)| match index {
            8 | 13 | 18 | 23 => c == '-',
            _ => c.is_ascii_digit() || ('a'..='f').contains(&c),
        });
    shape.then(|| text.parse().ok()).flatten()
}

/// A path segment; one that is not UTF-8 matches no Django pattern either.
fn path_text(segment: Result<Path<String>, PathRejection>) -> Option<String> {
    segment.ok().map(|Path(text)| text)
}

/// Django's `<slug:...>` converter.
fn django_slug(text: &str) -> bool {
    !text.is_empty()
        && text
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
}

async fn detail_by_id(
    State(state): State<Arc<AppState>>,
    route_id: Result<Path<String>, PathRejection>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    // A path Django's URL patterns would not match is left to Django.
    match path_text(route_id).as_deref().and_then(django_uuid) {
        Some(id) => detail(&state, summary::Lookup::Id(id), raw, &headers).await,
        None => outside_patterns(),
    }
}

async fn detail_by_slug(
    State(state): State<Arc<AppState>>,
    slug: Result<Path<String>, PathRejection>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    if let Some(slug) = path_text(slug).filter(|slug| django_slug(slug)) {
        detail(&state, summary::Lookup::Slug(slug), raw, &headers).await
    } else {
        outside_patterns()
    }
}

/// `RouteDetailView`, with the headers of `public_json`: public max-age, ETag, 304.
async fn detail(
    state: &AppState,
    lookup: summary::Lookup,
    raw: Option<String>,
    headers: &HeaderMap,
) -> Response {
    let query = query_pairs(&raw.unwrap_or_default());
    let include_geometry = query
        .iter()
        .filter(|(key, _)| key == "include")
        .flat_map(|(_, value)| value.split(','))
        .any(|item| params::python_strip(item) == "geometry");
    let base = pagination::absolute_base(headers, LIST_PATH, state.forwarded_host);
    match summary::detail(&state.pool, &lookup, include_geometry, &base).await {
        Ok(Some(body)) => cached_json(
            body.get().as_bytes().to_vec(),
            headers,
            state.spatial.http_max_age,
        ),
        Ok(None) => rejected(Rejection::NotFound("No Route matches the given query.")),
        Err(error) => unanswered(&error),
    }
}

/// `api_root`, byte for byte (Django's `JsonResponse` separators).
async fn api_root() -> Response {
    (
        [(
            header::CONTENT_TYPE,
            HeaderValue::from_static("application/json"),
        )],
        r#"{"service": "bikemapy-api", "version": "v1"}"#,
    )
        .into_response()
}

fn outside_patterns() -> Response {
    rejected(Rejection::NotImplemented("paths outside the URL patterns"))
}

/// DRF's `JSONRenderer` writes U+2028 and U+2029 as escapes; PostgreSQL and
/// serde_json write them raw. In valid JSON they only occur inside strings.
fn escape_line_separators(body: Vec<u8>) -> Vec<u8> {
    if !body.windows(2).any(|pair| pair == [0xE2, 0x80]) {
        return body;
    }
    let mut escaped = Vec::with_capacity(body.len() + 16);
    let mut i = 0;
    while i < body.len() {
        match body.get(i..i + 3) {
            Some([0xE2, 0x80, 0xA8]) => {
                escaped.extend_from_slice(b"\\u2028");
                i += 3;
            }
            Some([0xE2, 0x80, 0xA9]) => {
                escaped.extend_from_slice(b"\\u2029");
                i += 3;
            }
            _ => {
                escaped.push(body[i]);
                i += 1;
            }
        }
    }
    escaped
}

/// `SelectedRouteView`, with the headers of `public_json`: public max-age, ETag, 304.
async fn geometry_view(
    State(state): State<Arc<AppState>>,
    route_id: Result<Path<String>, PathRejection>,
    headers: HeaderMap,
) -> Response {
    let Some(id) = path_text(route_id).as_deref().and_then(django_uuid) else {
        return outside_patterns();
    };
    match selected::route(&state.pool, id).await {
        Ok(selected::Selected::Found(body)) => cached_json(
            body.get().as_bytes().to_vec(),
            &headers,
            state.spatial.http_max_age,
        ),
        Ok(selected::Selected::Missing(detail)) => rejected(Rejection::NotFound(detail)),
        Err(error) => unanswered(&error),
    }
}

/// `RouteGpxDownloadView`.
async fn gpx_view(
    State(state): State<Arc<AppState>>,
    route_id: Result<Path<String>, PathRejection>,
) -> Response {
    let Some(id) = path_text(route_id).as_deref().and_then(django_uuid) else {
        return outside_patterns();
    };
    let download = match gpx::download(&state.pool, &state.gpx, id).await {
        Ok(download) => download,
        Err(error) => return unanswered(&error),
    };
    let (disposition, mut response) = match download {
        gpx::Download::NoRoute => {
            return rejected(Rejection::NotFound("No Route matches the given query."));
        }
        gpx::Download::Unavailable => {
            return rejected(Rejection::NotFound("GPX download is unavailable."));
        }
        gpx::Download::Redirect {
            location,
            disposition,
        } => {
            let mut response = StatusCode::OK.into_response();
            let headers = response.headers_mut();
            match HeaderValue::from_str(&location) {
                Ok(location) => headers.insert("x-accel-redirect", location),
                Err(error) => return unanswered(&error),
            };
            headers.insert(
                header::X_CONTENT_TYPE_OPTIONS,
                HeaderValue::from_static("nosniff"),
            );
            (disposition, response)
        }
        gpx::Download::File { body, disposition } => (disposition, body.into_response()),
    };
    let headers = response.headers_mut();
    headers.insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/gpx+xml"),
    );
    match HeaderValue::from_str(&disposition) {
        Ok(disposition) => headers.insert(header::CONTENT_DISPOSITION, disposition),
        Err(error) => return unanswered(&error),
    };
    response
}

async fn threads_view(
    State(state): State<Arc<AppState>>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    let raw = raw.unwrap_or_default();
    let query = query_pairs(&raw);
    let request = match threads::parse(&query) {
        Ok(request) => request,
        Err(rejection) => return rejected(rejection),
    };
    let base = pagination::absolute_base(&headers, THREADS_PATH, state.forwarded_host);
    match threads::query(&state.pool, &request, &query, &raw, &base).await {
        Ok(body) => json_body(&body, &headers, state.spatial.http_max_age),
        Err(Failure::Rejected(rejection)) => rejected(rejection),
        Err(Failure::Database(error)) => unanswered(&error),
    }
}

/// The headers of `cached_public_json`: a public max-age and an ETag that
/// answers a matching `If-None-Match` with 304.
fn cached_json(body: Vec<u8>, request_headers: &HeaderMap, max_age: u32) -> Response {
    let body = escape_line_separators(body);
    let digest = Sha256::digest(&body);
    let hex: String = digest.iter().take(16).map(|b| format!("{b:02x}")).collect();
    let etag = format!("\"{hex}\"");
    let cache_control = format!("public, max-age={max_age}");
    let not_modified = request_headers
        .get(header::IF_NONE_MATCH)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| {
            value.split(',').any(|candidate| {
                // Django's `removeprefix("W/")`: one prefix, not every one.
                let candidate = candidate.trim();
                candidate.strip_prefix("W/").unwrap_or(candidate) == etag
            })
        });
    let status = if not_modified {
        StatusCode::NOT_MODIFIED
    } else {
        StatusCode::OK
    };
    let mut response = if not_modified {
        status.into_response()
    } else {
        (
            status,
            [(
                header::CONTENT_TYPE,
                HeaderValue::from_static("application/json"),
            )],
            body,
        )
            .into_response()
    };
    let headers = response.headers_mut();
    if let (Ok(etag), Ok(cache_control)) = (
        HeaderValue::from_str(&etag),
        HeaderValue::from_str(&cache_control),
    ) {
        headers.insert(header::ETAG, etag);
        headers.insert(header::CACHE_CONTROL, cache_control);
    }
    response
}

/// What api-rs could not answer (a database error, a full pool, a statement
/// timeout, a schema it does not know): 503, so nginx asks Django instead.
fn unanswered(error: &dyn std::error::Error) -> Response {
    tracing::error!(%error, "request left to Django");
    service_unavailable()
}

fn service_unavailable() -> Response {
    (
        StatusCode::SERVICE_UNAVAILABLE,
        Json(json!({"detail": "Service temporarily unavailable, try again later."})),
    )
        .into_response()
}

/// A request still running after `API_RS_REQUEST_TIMEOUT_MS` answers 503 (and
/// nginx asks Django); dropping it also drops its database query.
async fn request_timeout(
    State(state): State<Arc<AppState>>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let path = request.uri().path().to_owned();
    match tokio::time::timeout(state.request_timeout, next.run(request)).await {
        Ok(response) => response,
        Err(_) => {
            tracing::error!(path, "request timed out, left to Django");
            service_unavailable()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_follow_the_django_converters() {
        let id = "0b9f3a52-6c1e-4c3e-9a8e-2f1d4c5b6a7e";
        assert!(django_uuid(id).is_some());
        assert!(django_uuid(&id.to_uppercase()).is_none());
        assert!(django_uuid("0b9f3a526c1e4c3e9a8e2f1d4c5b6a7e").is_none());
        assert!(django_slug("okruh-kolem_prehrady-2"));
        assert!(!django_slug("okruh.kolem"));
        assert!(!django_slug("přehrada"));
    }
}
