//! `GET /api/v1/routes/viewport/`: simplified route lines inside a map viewport.
//!
//! Mirrors `ViewportRouteView` and `apps.catalogue.spatial.query_viewport` for
//! route lines, filtered as `filter_routes` in views_routes.py filters them.
//! Heatmap zooms, which this port does not serve yet, answer 501, so the proxy
//! can hand them to Django.

use serde::Serialize;
use serde_json::value::RawValue;
use sqlx::{PgPool, Postgres, QueryBuilder};

use crate::filters::{self, Filters, push_envelope, push_filters};
use crate::params::{Rejection, decimal, integer, param, python_strip, validation};
use uuid::Uuid;

use crate::config::Spatial;

/// Filters that make Django build a candidate queryset (`normalize_filter_inputs`).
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
pub struct Request {
    pub west: f64,
    pub south: f64,
    pub east: f64,
    pub north: f64,
    pub zoom: i32,
    pub max_routes: i64,
    /// `None` without any of `FILTER_NAMES`, when Django skips `filter_routes`.
    pub filters: Option<Filters>,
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
    let filters = if FILTER_NAMES
        .iter()
        .any(|name| param(query, name).is_some_and(|value| !python_strip(value).is_empty()))
    {
        Some(filters::parse(query)?)
    } else {
        None
    };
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
        filters,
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

impl Request {
    fn bounds(&self) -> [f64; 4] {
        [self.west, self.south, self.east, self.north]
    }
}

/// One round trip: candidates in id order, each with the browse line of the
/// closest stored zoom at or below the requested one.
fn build_query<'a>(
    request: &'a Request,
    spatial: &'a Spatial,
    browse_zoom: i32,
    rows: i64,
) -> QueryBuilder<'a, Postgres> {
    let mut sql = QueryBuilder::new(
        "WITH candidates AS (\
         SELECT r.id, r.slug, r.current_approved_version_id AS version_id, \
                COALESCE(NULLIF(r.admin_title_override, ''), NULLIF(r.display_title, ''), \
                         r.generated_title) AS title \
         FROM catalogue_route r",
    );
    if request.filters.is_some() {
        sql.push(" JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id");
    }
    sql.push(
        " WHERE r.lifecycle = 'published' AND r.current_approved_version_id IS NOT NULL \
         AND EXISTS (SELECT 1 FROM catalogue_routebrowsegeometry b \
         WHERE b.version_id = r.current_approved_version_id AND b.zoom <= ",
    )
    .push_bind(browse_zoom)
    .push(" AND b.zoom = ANY(")
    .push_bind(&spatial.browse_zooms)
    .push(") AND b.geometry && ");
    push_envelope(&mut sql, request.bounds());
    sql.push(" AND ST_Intersects(b.geometry, ");
    push_envelope(&mut sql, request.bounds());
    sql.push("))");
    if let Some(filters) = &request.filters {
        push_filters(&mut sql, filters);
    }
    sql.push(" ORDER BY r.id LIMIT ")
        .push_bind(rows)
        .push(
            ") SELECT c.id, c.slug, c.title, line.geometry FROM candidates c \
             CROSS JOIN LATERAL (SELECT ST_AsGeoJSON(b.geometry, ",
        )
        .push_bind(geojson_precision(browse_zoom))
        .push(
            ", 0) AS geometry FROM catalogue_routebrowsegeometry b \
             WHERE b.version_id = c.version_id AND b.zoom <= ",
        )
        .push_bind(browse_zoom)
        .push(" AND b.zoom = ANY(")
        .push_bind(&spatial.browse_zooms)
        .push(") ORDER BY b.zoom DESC LIMIT 1) line ORDER BY c.id");
    sql
}

pub async fn query(pool: &PgPool, spatial: &Spatial, request: &Request) -> sqlx::Result<Response> {
    let lowest = spatial.browse_zooms.first().copied().unwrap_or(12);
    let browse_zoom = request.zoom.max(lowest);
    // `_candidate_scan_limit` on PostGIS; one row more tells whether it overflowed.
    let scan_limit = spatial
        .max_candidate_scan
        .max(1)
        .min((request.max_routes + 1).max(1));
    let mut sql = build_query(request, spatial, browse_zoom, scan_limit + 1);
    let rows: Vec<(Uuid, String, String, String)> = sql.build_query_as().fetch_all(pool).await?;
    let candidate_overflow = rows.len() as i64 > scan_limit;
    let candidates = rows.len().min(scan_limit as usize);
    let max_routes = request.max_routes as usize;
    let mut routes = Vec::with_capacity(candidates.min(max_routes));
    for (id, slug, title, geometry) in rows.into_iter().take(candidates.min(max_routes)) {
        // Django parses this PostGIS text with `json.loads`: whole numbers stay
        // integers, the rest become Python floats (`1e-05`, not `0.00001`).
        let geometry = RawValue::from_string(crate::summary::python_floats(&geometry, true))
            .map_err(|e| sqlx::Error::Decode(e.into()))?;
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
                max_routes: 50,
                filters: None,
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
    fn heatmap_requests_are_left_to_django() {
        let heatmap = Spatial {
            route_lines_min_zoom: 9,
            ..Spatial::default()
        };
        assert_eq!(
            parse(&viewport(&[("zoom", "7"), ("search", "brno")]), &heatmap),
            Err(Rejection::NotImplemented("heatmap cells"))
        );
        assert!(parse(&viewport(&[("zoom", "9")]), &heatmap).is_ok());
    }

    fn filters(extra: &[(&str, &str)]) -> Result<Option<Filters>, Rejection> {
        parse(&viewport(extra), &Spatial::default()).map(|request| request.filters)
    }

    #[test]
    fn filters_apply_only_with_one_of_the_viewport_filter_names() {
        // A blank filter is no filter, as in normalize_filter_inputs, and the
        // aliases alone do not switch filtering on.
        assert_eq!(
            filters(&[("search", "  "), ("min_distance", "5")]),
            Ok(None)
        );
        assert_eq!(
            filters(&[
                ("category", " mtb "),
                ("min_distance", "5"),
                ("max_ascent_m", " 200.5 "),
                ("loop_status", "loop"),
                ("thread", "+7"),
            ]),
            Ok(Some(Filters {
                category: Some("mtb".into()),
                numeric: vec![
                    ("distance_m", ">=", "5".into()),
                    ("ascent_m", "<=", "200.5".into()),
                ],
                loop_status: Some("loop".into()),
                thread: Some(7),
                bbox: Some([14.0, 49.0, 15.0, 50.0]),
                ..Filters::default()
            }))
        );
    }

    #[test]
    fn filter_errors_match_filter_routes() {
        assert_eq!(
            filters(&[("year", "1989")]),
            Err(bad("year must be between 1990 and 2100").unwrap_err())
        );
        assert_eq!(
            filters(&[("year", "2020.5")]),
            Err(bad("year must be an integer").unwrap_err())
        );
        // Labels follow Django's table, aliases included, and come before thread.
        assert_eq!(
            filters(&[("author", "x"), ("max_elevation", "high"), ("thread", "x")]),
            Err(bad("elevation must be a decimal number").unwrap_err())
        );
        assert_eq!(
            filters(&[("thread", "1"), ("min_distance_m", " ")]),
            Err(bad("min_distance_m must be a decimal number").unwrap_err())
        );
        assert_eq!(
            filters(&[("thread", "seven")]),
            Err(bad("thread must be an integer").unwrap_err())
        );
        // Filter errors win over the viewport checks that run after them.
        assert_eq!(
            parse(
                &viewport(&[("year", "1"), ("limit", "-1")]),
                &Spatial::default()
            ),
            bad("year must be between 1990 and 2100")
        );
    }

    #[test]
    fn precision_follows_the_python_table() {
        let expected = [(5, 3), (8, 4), (10, 4), (11, 5), (14, 5), (16, 6), (17, 6)];
        for (zoom, places) in expected {
            assert_eq!(geojson_precision(zoom), places, "zoom {zoom}");
        }
    }
}
