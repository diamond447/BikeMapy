//! BikeMapy public read API in Rust.
//!
//! It reads the PostgreSQL/PostGIS database the Django backend owns and never
//! writes to it. Django keeps the schema, the admin, ingestion and every write.

mod config;
mod healthcheck;
mod viewport;

use std::sync::Arc;

use axum::extract::{RawQuery, State};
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
use viewport::Rejection;

struct AppState {
    pool: PgPool,
    spatial: Spatial,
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
    // Connect lazily so the process starts (and reports unready) before the database.
    let pool = PgPoolOptions::new()
        .max_connections(config.max_connections)
        // Fail a request (and readiness) quickly instead of queueing for 30 s.
        .acquire_timeout(std::time::Duration::from_secs(2))
        .connect_lazy_with(config.database.clone());
    let cors = cors_layer(&config);
    let state = Arc::new(AppState {
        pool,
        spatial: config.spatial.clone(),
    });
    let app = Router::new()
        .route(
            "/health/live/",
            get(|| async { Json(json!({"status": "live"})) }),
        )
        .route("/health/ready/", get(ready))
        .route("/api/v1/routes/viewport/", get(viewport_view))
        .layer(cors)
        .with_state(state);
    let listener = tokio::net::TcpListener::bind(config.bind).await?;
    tracing::info!("listening on {}", config.bind);
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown())
        .await?;
    Ok(())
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
/// public API is read without credentials.
fn cors_layer(config: &Config) -> CorsLayer {
    let origins = config.cors_origins.clone();
    let regex = config.cors_origin_regex.clone();
    CorsLayer::new()
        .allow_methods([Method::GET, Method::HEAD, Method::OPTIONS])
        .allow_origin(AllowOrigin::predicate(move |origin: &HeaderValue, _| {
            origin.to_str().is_ok_and(|origin| {
                origins.iter().any(|allowed| allowed == origin)
                    || regex.as_ref().is_some_and(|regex| regex.is_match(origin))
            })
        }))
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

async fn viewport_view(
    State(state): State<Arc<AppState>>,
    RawQuery(raw): RawQuery,
    headers: HeaderMap,
) -> Response {
    let query: Vec<(String, String)> = form_urlencoded::parse(raw.unwrap_or_default().as_bytes())
        .into_owned()
        .collect();
    let request = match viewport::parse(&query, &state.spatial) {
        Ok(request) => request,
        Err(Rejection::BadRequest(detail)) => {
            return (StatusCode::BAD_REQUEST, Json(json!({"detail": detail}))).into_response();
        }
        Err(Rejection::NotImplemented(what)) => {
            return (
                StatusCode::NOT_IMPLEMENTED,
                Json(json!({"detail": format!("{what} are served by the Django backend")})),
            )
                .into_response();
        }
    };
    match viewport::query(&state.pool, &state.spatial, &request).await {
        Ok(body) => match serde_json::to_vec(&body) {
            Ok(body) => cached_json(body, &headers, state.spatial.http_max_age),
            Err(error) => internal_error(&error),
        },
        Err(error) => internal_error(&error),
    }
}

/// The headers of `cached_public_json`: a public max-age and an ETag that
/// answers a matching `If-None-Match` with 304.
fn cached_json(body: Vec<u8>, request_headers: &HeaderMap, max_age: u32) -> Response {
    let digest = Sha256::digest(&body);
    let hex: String = digest.iter().take(16).map(|b| format!("{b:02x}")).collect();
    let etag = format!("\"{hex}\"");
    let cache_control = format!("public, max-age={max_age}");
    let not_modified = request_headers
        .get(header::IF_NONE_MATCH)
        .and_then(|value| value.to_str().ok())
        .is_some_and(|value| {
            value
                .split(',')
                .any(|candidate| candidate.trim().trim_start_matches("W/") == etag)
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

fn internal_error(error: &dyn std::error::Error) -> Response {
    tracing::error!(%error, "viewport query failed");
    (
        StatusCode::INTERNAL_SERVER_ERROR,
        Json(json!({"detail": "A server error occurred."})),
    )
        .into_response()
}
