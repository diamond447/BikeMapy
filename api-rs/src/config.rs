//! Settings read from the same environment variables as the Django backend, so
//! both processes can share `deploy/.env.production`.

use std::env;
use std::net::SocketAddr;

use regex::Regex;
use sqlx::postgres::PgConnectOptions;

/// The spatial limits of `apps.catalogue.spatial`, with the same defaults.
#[derive(Clone, Debug)]
pub struct Spatial {
    pub browse_zooms: Vec<i32>,
    pub heatmap_zooms: Vec<i32>,
    pub route_lines_min_zoom: i32,
    pub hard_max_routes: i64,
    pub max_candidate_scan: i64,
    pub max_width_degrees: f64,
    pub max_height_degrees: f64,
    pub http_max_age: u32,
}

impl Spatial {
    pub fn from_env() -> Result<Self, String> {
        Ok(Self {
            browse_zooms: zoom_list("SPATIAL_BROWSE_ZOOMS", "6,8,10,12,14", 12)?,
            heatmap_zooms: zoom_list("SPATIAL_HEATMAP_ZOOMS", "3,4,5,6,7,8", 6)?,
            route_lines_min_zoom: number("SPATIAL_ROUTE_LINES_MIN_ZOOM", 0)?,
            hard_max_routes: number("SPATIAL_HARD_MAX_ROUTES_PER_QUERY", 2000)?,
            max_candidate_scan: number("SPATIAL_MAX_CANDIDATE_SCAN", 5000)?,
            max_width_degrees: number("SPATIAL_MAX_VIEWPORT_WIDTH_DEGREES", 90.0)?,
            max_height_degrees: number("SPATIAL_MAX_VIEWPORT_HEIGHT_DEGREES", 90.0)?,
            http_max_age: number("SPATIAL_HTTP_MAX_AGE", 60)?,
        })
    }
}

impl Default for Spatial {
    fn default() -> Self {
        Self {
            browse_zooms: vec![6, 8, 10, 12, 14],
            heatmap_zooms: vec![3, 4, 5, 6, 7, 8],
            route_lines_min_zoom: 0,
            hard_max_routes: 2000,
            max_candidate_scan: 5000,
            max_width_degrees: 90.0,
            max_height_degrees: 90.0,
            http_max_age: 60,
        }
    }
}

pub struct Config {
    pub bind: SocketAddr,
    pub database: PgConnectOptions,
    pub max_connections: u32,
    pub cors_origins: Vec<String>,
    pub cors_origin_regex: Option<Regex>,
    pub spatial: Spatial,
    /// Django's `USE_X_FORWARDED_HOST`.
    pub forwarded_host: bool,
    pub gpx: crate::gpx::Storage,
    /// Django's `DEBUG`, which turns HSTS off.
    pub debug: bool,
    /// Django's `ALLOWED_HOSTS`.
    pub allowed_hosts: Vec<String>,
    pub statement_timeout_ms: u64,
    pub request_timeout: std::time::Duration,
}

impl Config {
    pub fn from_env() -> Result<Self, String> {
        let database = match env::var("DATABASE_URL") {
            Ok(url) => url.parse().map_err(|e| format!("DATABASE_URL: {e}"))?,
            Err(_) => PgConnectOptions::new()
                .host(&text("POSTGRES_HOST", "localhost"))
                .port(number("POSTGRES_PORT", 5432)?)
                .database(&text("POSTGRES_DB", "bikemapy"))
                .username(&text("POSTGRES_USER", "bikemapy"))
                .password(&text("POSTGRES_PASSWORD", "")),
        };
        let regex = text(
            "READ_ONLY_PREVIEW_ORIGIN_REGEX",
            r"\Ahttps://([a-z0-9-]+\.)+bikemapy\.pages\.dev\Z",
        );
        Ok(Self {
            bind: text("API_RS_BIND", "0.0.0.0:8001")
                .parse()
                .map_err(|e| format!("API_RS_BIND: {e}"))?,
            database,
            max_connections: number("API_RS_DB_MAX_CONNECTIONS", 10)?,
            cors_origins: text("CORS_ALLOWED_ORIGINS", "http://localhost:5173")
                .split(',')
                .filter(|origin| !origin.is_empty())
                .map(str::to_owned)
                .collect(),
            cors_origin_regex: if regex.is_empty() {
                None
            } else {
                Some(python_regex(&regex)?)
            },
            spatial: Spatial::from_env()?,
            forwarded_host: flag("USE_X_FORWARDED_HOST"),
            gpx: crate::gpx::Storage {
                // The backend image's path; production sets it explicitly.
                media_root: text("DJANGO_MEDIA_ROOT", "/app/storage/media").into(),
                internal_redirect: flag("GPX_INTERNAL_REDIRECT"),
            },
            debug: flag_or("DJANGO_DEBUG", true),
            allowed_hosts: text("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
                .split(',')
                .filter(|host| !host.is_empty())
                .map(str::to_owned)
                .collect(),
            statement_timeout_ms: number("API_RS_STATEMENT_TIMEOUT_MS", 8000)?,
            request_timeout: std::time::Duration::from_millis(number(
                "API_RS_REQUEST_TIMEOUT_MS",
                10_000,
            )?),
        })
    }
}

fn text(name: &str, default: &str) -> String {
    env::var(name).unwrap_or_else(|_| default.to_owned())
}

/// `env_bool` in settings.py.
fn flag(name: &str) -> bool {
    flag_or(name, false)
}

fn flag_or(name: &str, default: bool) -> bool {
    env::var(name).map_or(default, |value| {
        matches!(value.to_lowercase().as_str(), "1" | "true" | "yes" | "on")
    })
}

fn number<T: std::str::FromStr>(name: &str, default: T) -> Result<T, String>
where
    T::Err: std::fmt::Display,
{
    // Blank counts as unset, like `env_int` in settings.py; compose passes
    // variables the env file leaves out as blank.
    match env::var(name) {
        Ok(raw) if !raw.trim().is_empty() => raw.trim().parse().map_err(|e| format!("{name}: {e}")),
        _ => Ok(default),
    }
}

/// Sorted, de-duplicated zooms in 0..=22, like `browse_zooms()` in Python.
fn zoom_list(name: &str, default: &str, fallback: i32) -> Result<Vec<i32>, String> {
    parse_zoom_list(&text(name, default), fallback).map_err(|e| format!("{name}: {e}"))
}

pub fn parse_zoom_list(raw: &str, fallback: i32) -> Result<Vec<i32>, std::num::ParseIntError> {
    let mut zooms = raw
        .split(',')
        .map(str::trim)
        .filter(|item| !item.is_empty())
        .map(str::parse)
        .collect::<Result<Vec<i32>, _>>()?;
    zooms.sort_unstable();
    zooms.dedup();
    zooms.retain(|zoom| (0..=22).contains(zoom));
    if zooms.is_empty() {
        zooms.push(fallback);
    }
    Ok(zooms)
}

/// Python's `re.match`: anchored at the start, with the anchors `\A` and `\Z`
/// Django settings use.
pub fn python_regex(pattern: &str) -> Result<Regex, String> {
    let pattern = pattern.replace(r"\A", "^").replace(r"\Z", "$");
    Regex::new(&format!("^(?:{pattern})"))
        .map_err(|e| format!("READ_ONLY_PREVIEW_ORIGIN_REGEX: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zoom_lists_follow_the_python_rules() {
        assert_eq!(parse_zoom_list("14, 6,8,8,30", 12).unwrap(), vec![6, 8, 14]);
        assert_eq!(parse_zoom_list("", 12).unwrap(), vec![12]);
        assert!(parse_zoom_list("6,x", 12).is_err());
    }

    #[test]
    fn preview_origins_match_like_django() {
        let regex = python_regex(r"\Ahttps://([a-z0-9-]+\.)+bikemapy\.pages\.dev\Z").unwrap();
        assert!(regex.is_match("https://abc123.bikemapy.pages.dev"));
        assert!(!regex.is_match("https://bikemapy.pages.dev.evil.example"));
        assert!(!regex.is_match("http://abc.bikemapy.pages.dev"));
        // re.match anchors at the start even without \A.
        let unanchored = python_regex(r"https://[a-z]+\.example\Z").unwrap();
        assert!(unanchored.is_match("https://app.example"));
        assert!(!unanchored.is_match("http://evil/?https://app.example"));
    }
}
