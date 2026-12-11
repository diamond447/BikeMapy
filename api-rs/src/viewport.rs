//! `GET /api/v1/routes/viewport/`: simplified route lines inside a map viewport.
//!
//! Mirrors `ViewportRouteView` and `apps.catalogue.spatial.query_viewport` for the
//! unfiltered route-line case. Requests this port does not serve yet (route
//! filters, heatmap zooms) answer 501, so the proxy can hand them to Django.

use serde::Serialize;
use serde_json::value::RawValue;
use sqlx::PgPool;
use uuid::Uuid;

use crate::config::Spatial;

/// Filters that make Django build a candidate queryset; not ported yet.
const FILTER_NAMES: [&str; 9] = [
    "search",
    "author",
    "year",
    "category",
    "min_distance_m",
    "max_distance_m",
    "min_ascent_m",
    "max_ascent_m",
    "thread",
];

#[derive(Debug, PartialEq)]
pub enum Rejection {
    /// 400 with DRF's `{"detail": ...}` body.
    BadRequest(String),
    /// 501: valid, but only the Django backend answers it so far.
    NotImplemented(&'static str),
}

#[derive(Debug, PartialEq)]
pub struct Request {
    pub west: f64,
    pub south: f64,
    pub east: f64,
    pub north: f64,
    pub zoom: i32,
    pub max_routes: i64,
}

#[derive(Serialize)]
pub struct Response {
    mode: &'static str,
    zoom: i32,
    cells: [(); 0],
    routes: Vec<RouteLine>,
    truncated: bool,
}

#[derive(Serialize)]
struct RouteLine {
    id: Uuid,
    slug: String,
    title: String,
    geometry: Box<RawValue>,
}

/// Django's `QueryDict.get`: the last value of a repeated parameter.
fn param<'a>(query: &'a [(String, String)], name: &str) -> Option<&'a str> {
    query
        .iter()
        .rev()
        .find(|(key, _)| key == name)
        .map(|(_, value)| value.as_str())
}

/// `_decimal` in views_routes.py: Python's `Decimal`, then `float`.
fn decimal(raw: &str, name: &str) -> Result<f64, Rejection> {
    let value = raw.trim();
    let word = value.trim_start_matches(['+', '-']).to_ascii_lowercase();
    if matches!(word.as_str(), "inf" | "infinity" | "nan" | "snan") {
        return Err(Rejection::BadRequest(format!(
            "{name} must be a finite decimal number"
        )));
    }
    let digits = value.trim_start_matches(['+', '-']);
    let plain = !digits.is_empty()
        && digits
            .chars()
            .all(|c| c.is_ascii_digit() || matches!(c, '.' | 'e' | 'E' | '+' | '-'));
    match value.parse::<f64>() {
        Ok(number) if plain => Ok(number),
        _ => Err(Rejection::BadRequest(format!(
            "{name} must be a decimal number"
        ))),
    }
}

/// `_int` in views_routes.py: Python's `int(str)`.
fn integer(raw: &str, name: &str) -> Result<i64, Rejection> {
    raw.trim()
        .parse()
        .map_err(|_| Rejection::BadRequest(format!("{name} must be an integer")))
}

/// Django re-raises a `ValidationError` as `ParseError(str(exc))`, which renders
/// the message inside a Python list.
fn validation(message: &str) -> Rejection {
    Rejection::BadRequest(format!("['{message}']"))
}

/// Validate a query in the order the Django view does, so errors match.
pub fn parse(query: &[(String, String)], spatial: &Spatial) -> Result<Request, Rejection> {
    let mut bounds = [0.0; 4];
    for (slot, name) in bounds.iter_mut().zip(["west", "south", "east", "north"]) {
        let raw = param(query, name)
            .ok_or_else(|| Rejection::BadRequest(format!("{name} is required")))?;
        *slot = decimal(raw, name)?;
    }
    let [west, south, east, north] = bounds;
    let zoom = integer(
        param(query, "zoom").ok_or_else(|| Rejection::BadRequest("zoom is required".into()))?,
        "zoom",
    )?;
    let max_routes = integer(param(query, "limit").unwrap_or("2000"), "limit")?;
    let max_cells = integer(param(query, "cell_limit").unwrap_or("10000"), "cell_limit")?;
    if FILTER_NAMES
        .iter()
        .any(|name| param(query, name).is_some_and(|value| !value.trim().is_empty()))
    {
        return Err(Rejection::NotImplemented("route filters"));
    }
    if max_routes < 0 || max_cells < 0 {
        return Err(validation("query limits cannot be negative"));
    }
    if !(-180.0 <= west
        && west < east
        && east <= 180.0
        && -90.0 <= south
        && south < north
        && north <= 90.0)
    {
        return Err(validation(
            "viewport bounds must satisfy -180 <= west < east <= 180 and -90 <= south < north <= 90",
        ));
    }
    if east - west > spatial.max_width_degrees {
        return Err(validation("viewport is too wide"));
    }
    if north - south > spatial.max_height_degrees {
        return Err(validation("viewport is too tall"));
    }
    if !(0..=22).contains(&zoom) {
        return Err(validation("zoom must be between 0 and 22"));
    }
    let zoom = zoom as i32;
    let heatmap_max = spatial.heatmap_zooms.iter().copied().max().unwrap_or(6);
    if zoom <= heatmap_max && zoom < spatial.route_lines_min_zoom {
        return Err(Rejection::NotImplemented("heatmap cells"));
    }
    Ok(Request {
        west,
        south,
        east,
        north,
        zoom,
        max_routes: max_routes.min(spatial.hard_max_routes),
    })
}

/// `simplification_tolerance_m`: half a Web-Mercator pixel at the equator.
fn simplification_tolerance_m(zoom: i32) -> f64 {
    (156_543.033_928_040_97 / 2f64.powi(zoom) * 0.5).max(0.5)
}

/// `browse_geojson_precision`: the fewest decimals whose step stays under a
/// quarter of the zoom's simplification tolerance.
pub fn geojson_precision(zoom: i32) -> i32 {
    let step_degrees = simplification_tolerance_m(zoom) / 111_320.0 / 4.0;
    (-step_degrees.log10()).ceil().max(0.0) as i32
}

/// One round trip: candidates in id order, each with the browse line of the
/// closest stored zoom at or below the requested one.
const QUERY: &str = r#"
WITH candidates AS (
    SELECT r.id, r.slug, r.current_approved_version_id AS version_id,
           COALESCE(NULLIF(r.admin_title_override, ''), NULLIF(r.display_title, ''),
                    r.generated_title) AS title
    FROM catalogue_route r
    WHERE r.lifecycle = 'published'
      AND r.current_approved_version_id IS NOT NULL
      AND EXISTS (
          SELECT 1 FROM catalogue_routebrowsegeometry b
          WHERE b.version_id = r.current_approved_version_id
            AND b.zoom <= $5 AND b.zoom = ANY($6)
            AND b.geometry && ST_MakeEnvelope($1, $2, $3, $4, 4326)
            AND ST_Intersects(b.geometry, ST_MakeEnvelope($1, $2, $3, $4, 4326)))
    ORDER BY r.id
    LIMIT $7
)
SELECT c.id, c.slug, c.title, line.geometry
FROM candidates c
CROSS JOIN LATERAL (
    SELECT ST_AsGeoJSON(b.geometry, $8, 0) AS geometry
    FROM catalogue_routebrowsegeometry b
    WHERE b.version_id = c.version_id AND b.zoom <= $5 AND b.zoom = ANY($6)
    ORDER BY b.zoom DESC
    LIMIT 1
) line
ORDER BY c.id
"#;

pub async fn query(pool: &PgPool, spatial: &Spatial, request: &Request) -> sqlx::Result<Response> {
    let lowest = spatial.browse_zooms.first().copied().unwrap_or(12);
    let browse_zoom = request.zoom.max(lowest);
    // `_candidate_scan_limit` on PostGIS; one row more tells whether it overflowed.
    let scan_limit = spatial
        .max_candidate_scan
        .max(1)
        .min((request.max_routes + 1).max(1));
    let rows: Vec<(Uuid, String, String, String)> = sqlx::query_as(QUERY)
        .bind(request.west)
        .bind(request.south)
        .bind(request.east)
        .bind(request.north)
        .bind(browse_zoom)
        .bind(&spatial.browse_zooms)
        .bind(scan_limit + 1)
        .bind(geojson_precision(browse_zoom))
        .fetch_all(pool)
        .await?;
    let candidate_overflow = rows.len() as i64 > scan_limit;
    let candidates = rows.len().min(scan_limit as usize);
    let max_routes = request.max_routes as usize;
    let mut routes = Vec::with_capacity(candidates.min(max_routes));
    for (id, slug, title, geometry) in rows.into_iter().take(candidates.min(max_routes)) {
        let geometry =
            RawValue::from_string(geometry).map_err(|e| sqlx::Error::Decode(e.into()))?;
        routes.push(RouteLine {
            id,
            slug,
            title,
            geometry,
        });
    }
    Ok(Response {
        mode: "routes",
        zoom: request.zoom,
        cells: [],
        routes,
        truncated: candidates > max_routes || candidate_overflow,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn query(pairs: &[(&str, &str)]) -> Vec<(String, String)> {
        pairs
            .iter()
            .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
            .collect()
    }

    fn viewport(extra: &[(&str, &str)]) -> Vec<(String, String)> {
        let mut pairs = vec![
            ("west", "14"),
            ("south", "49"),
            ("east", "15"),
            ("north", "50"),
            ("zoom", "10"),
        ];
        pairs.extend_from_slice(extra);
        query(&pairs)
    }

    fn bad(detail: &str) -> Result<Request, Rejection> {
        Err(Rejection::BadRequest(detail.to_owned()))
    }

    #[test]
    fn parses_a_plain_viewport() {
        let request = parse(&viewport(&[("limit", "50")]), &Spatial::default()).unwrap();
        assert_eq!(
            request,
            Request {
                west: 14.0,
                south: 49.0,
                east: 15.0,
                north: 50.0,
                zoom: 10,
                max_routes: 50
            }
        );
    }

    #[test]
    fn errors_match_the_django_view() {
        let spatial = Spatial::default();
        assert_eq!(parse(&query(&[]), &spatial), bad("west is required"));
        assert_eq!(
            parse(&viewport(&[("west", "abc")]), &spatial),
            bad("west must be a decimal number")
        );
        assert_eq!(
            parse(&viewport(&[("north", "Infinity")]), &spatial),
            bad("north must be a finite decimal number")
        );
        assert_eq!(
            parse(&viewport(&[("zoom", "1.5")]), &spatial),
            bad("zoom must be an integer")
        );
        assert_eq!(
            parse(&viewport(&[("west", "16")]), &spatial),
            bad(
                "['viewport bounds must satisfy -180 <= west < east <= 180 and -90 <= south < north <= 90']"
            )
        );
        assert_eq!(
            parse(&viewport(&[("limit", "-1")]), &spatial),
            bad("['query limits cannot be negative']")
        );
        assert_eq!(
            parse(&viewport(&[("zoom", "23")]), &spatial),
            bad("['zoom must be between 0 and 22']")
        );
        assert_eq!(
            parse(&viewport(&[("west", "-100"), ("east", "0")]), &spatial),
            bad("['viewport is too wide']")
        );
    }

    #[test]
    fn the_last_repeated_value_wins_and_limits_are_capped() {
        let request = parse(
            &viewport(&[("zoom", "12"), ("limit", "999999")]),
            &Spatial::default(),
        )
        .unwrap();
        assert_eq!((request.zoom, request.max_routes), (12, 2000));
    }

    #[test]
    fn filtered_and_heatmap_requests_are_left_to_django() {
        assert_eq!(
            parse(&viewport(&[("category", "mtb")]), &Spatial::default()),
            Err(Rejection::NotImplemented("route filters"))
        );
        // A blank filter is no filter, as in normalize_filter_inputs.
        assert!(parse(&viewport(&[("search", "  ")]), &Spatial::default()).is_ok());
        let heatmap = Spatial {
            route_lines_min_zoom: 9,
            ..Spatial::default()
        };
        assert_eq!(
            parse(&viewport(&[("zoom", "7")]), &heatmap),
            Err(Rejection::NotImplemented("heatmap cells"))
        );
        assert!(parse(&viewport(&[("zoom", "9")]), &heatmap).is_ok());
    }

    #[test]
    fn precision_follows_the_python_table() {
        let expected = [(5, 3), (8, 4), (10, 4), (11, 5), (14, 5), (16, 6), (17, 6)];
        for (zoom, places) in expected {
            assert_eq!(geojson_precision(zoom), places, "zoom {zoom}");
        }
    }
}
