//! `GET /api/v1/routes/viewport/`: simplified route lines inside a map viewport.
//!
//! Mirrors `ViewportRouteView` and `apps.catalogue.spatial.query_viewport` for
//! route lines, filtered as `filter_routes` in views_routes.py filters them.
//! Heatmap zooms, which this port does not serve yet, answer 501, so the proxy
//! can hand them to Django.

use serde::Serialize;
use serde_json::value::RawValue;
use sqlx::{PgPool, Postgres, QueryBuilder};
use uuid::Uuid;

use crate::config::Spatial;

/// Django's `TIME_ZONE`, in which `posted_at__year` draws a year's bounds.
const TIME_ZONE: &str = "Europe/Prague";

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
pub enum Rejection {
    /// 400 with DRF's `{"detail": ...}` body.
    BadRequest(String),
    /// 501: valid, but only the Django backend answers it so far.
    NotImplemented(&'static str),
}

/// `filter_routes`' numeric parameters, aliases included, in its order:
/// (parameter, column of the current approved version, operator, error label).
const NUMERIC_FILTERS: [(&str, &str, &str, &str); 12] = [
    ("min_distance", "distance_m", ">=", "distance"),
    ("max_distance", "distance_m", "<=", "distance"),
    ("min_distance_m", "distance_m", ">=", "min_distance_m"),
    ("max_distance_m", "distance_m", "<=", "max_distance_m"),
    ("min_elevation", "ascent_m", ">=", "elevation"),
    ("max_elevation", "ascent_m", "<=", "elevation"),
    ("min_ascent_m", "ascent_m", ">=", "min_ascent_m"),
    ("max_ascent_m", "ascent_m", "<=", "max_ascent_m"),
    ("distance_min", "distance_m", ">=", "distance_min"),
    ("distance_max", "distance_m", "<=", "distance_max"),
    ("elevation_min", "ascent_m", ">=", "elevation_min"),
    ("elevation_max", "ascent_m", "<=", "elevation_max"),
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

/// What `filter_routes` applies; the viewport's bounds filter is implied.
#[derive(Debug, Default, PartialEq)]
pub struct Filters {
    search: Option<String>,
    author: Option<String>,
    year: Option<i64>,
    category: Option<String>,
    /// (column, operator, decimal text) in `NUMERIC_FILTERS` order.
    numeric: Vec<(&'static str, &'static str, String)>,
    loop_status: Option<String>,
    thread: Option<i64>,
    source_status: Option<String>,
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

/// `params.get(name, "").strip()`, `None` when blank.
fn stripped(query: &[(String, String)], name: &str) -> Option<String> {
    param(query, name)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
}

/// `filter_routes`: every filter it reads, validated in its order.
fn parse_filters(query: &[(String, String)]) -> Result<Filters, Rejection> {
    let mut filters = Filters {
        search: stripped(query, "search"),
        author: stripped(query, "author"),
        ..Filters::default()
    };
    if let Some(year) = stripped(query, "year") {
        let year = integer(&year, "year")?;
        if !(1990..=2100).contains(&year) {
            return Err(Rejection::BadRequest(
                "year must be between 1990 and 2100".into(),
            ));
        }
        filters.year = Some(year);
    }
    filters.category = stripped(query, "category");
    for (name, column, operator, label) in NUMERIC_FILTERS {
        // Not stripped first: a blank-but-present value fails as a decimal.
        if let Some(raw) = param(query, name).filter(|raw| !raw.is_empty()) {
            decimal(raw, label)?;
            filters
                .numeric
                .push((column, operator, raw.trim().to_owned()));
        }
    }
    filters.loop_status = stripped(query, "loop_status");
    if let Some(thread) = stripped(query, "thread") {
        filters.thread = Some(integer(&thread, "thread")?);
    }
    filters.source_status = stripped(query, "source_status");
    Ok(filters)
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
    let filters = if FILTER_NAMES
        .iter()
        .any(|name| param(query, name).is_some_and(|value| !value.trim().is_empty()))
    {
        Some(parse_filters(query)?)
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

fn push_envelope(sql: &mut QueryBuilder<'_, Postgres>, request: &Request) {
    sql.push("ST_MakeEnvelope(")
        .push_bind(request.west)
        .push(", ")
        .push_bind(request.south)
        .push(", ")
        .push_bind(request.east)
        .push(", ")
        .push_bind(request.north)
        .push(", 4326)");
}

/// `_source_exists`: a direct or actively merged source cites a post `p` (with
/// author `a` when `author_join`) that `predicate` accepts.
fn push_source_exists(
    sql: &mut QueryBuilder<'_, Postgres>,
    author_join: bool,
    predicate: impl Fn(&mut QueryBuilder<'_, Postgres>),
) {
    let joins = if author_join {
        " JOIN catalogue_routesourcepost sp ON sp.source_id = s.id \
          JOIN catalogue_forumpost p ON p.id = sp.post_id \
          JOIN catalogue_forumauthor a ON a.id = p.author_id"
    } else {
        " JOIN catalogue_routesourcepost sp ON sp.source_id = s.id \
          JOIN catalogue_forumpost p ON p.id = sp.post_id"
    };
    sql.push(" AND (EXISTS (SELECT 1 FROM catalogue_routesource s")
        .push(joins)
        .push(" WHERE s.route_id = r.id AND ");
    predicate(sql);
    sql.push(") OR EXISTS (SELECT 1 FROM catalogue_routesource s")
        .push(joins)
        .push(
            " JOIN catalogue_routesourcemerge m ON m.source_id = s.id \
             WHERE m.active AND m.canonical_route_id = r.id AND ",
        );
    predicate(sql);
    sql.push("))");
}

/// The thread and author halves of the search, `post_column IN (...)` over the
/// threads or authors the text matches.
fn push_search_matches(sql: &mut QueryBuilder<'_, Postgres>, search: &str, threads: bool) {
    if threads {
        sql.push(
            "p.thread_id IN (SELECT t.id FROM catalogue_forumthread t WHERE \
             (to_tsvector('simple'::regconfig, COALESCE(t.title, '')) \
              || to_tsvector('simple'::regconfig, COALESCE(t.locality, ''))) \
             @@ websearch_to_tsquery('simple'::regconfig, ",
        )
        .push_bind(search.to_owned())
        .push(") OR t.title % ")
        .push_bind(search.to_owned())
        .push(" OR t.locality % ")
        .push_bind(search.to_owned())
        .push(")");
    } else {
        sql.push(
            "p.author_id IN (SELECT a.id FROM catalogue_forumauthor a WHERE \
             to_tsvector('simple'::regconfig, COALESCE(a.username, '')) \
             @@ websearch_to_tsquery('simple'::regconfig, ",
        )
        .push_bind(search.to_owned())
        .push(") OR a.username % ")
        .push_bind(search.to_owned())
        .push(")");
    }
}

/// `filter_routes` on PostgreSQL, as predicates on route `r` and its current
/// approved version `v`. Same expressions as Django, so the same indexes serve.
fn push_filters(sql: &mut QueryBuilder<'_, Postgres>, request: &Request, filters: &Filters) {
    if let Some(search) = &filters.search {
        sql.push(
            " AND (((to_tsvector('simple'::regconfig, COALESCE(r.display_title, '')) \
               || to_tsvector('simple'::regconfig, COALESCE(r.generated_title, ''))) \
               || to_tsvector('simple'::regconfig, COALESCE(r.thread_title, ''))) \
             @@ websearch_to_tsquery('simple'::regconfig, ",
        )
        .push_bind(search.clone())
        .push(") OR r.display_title % ")
        .push_bind(search.clone())
        .push(" OR r.generated_title % ")
        .push_bind(search.clone());
        // Threads and authors first, then routes through IN, as in Django.
        for threads in [true, false] {
            sql.push(
                " OR r.id IN (SELECT s.route_id FROM catalogue_routesource s \
                 JOIN catalogue_routesourcepost sp ON sp.source_id = s.id \
                 WHERE sp.post_id IN (SELECT p.id FROM catalogue_forumpost p WHERE ",
            );
            push_search_matches(sql, search, threads);
            sql.push("))");
        }
        for threads in [true, false] {
            sql.push(
                " OR r.id IN (SELECT m.canonical_route_id FROM catalogue_routesourcemerge m \
                 JOIN catalogue_routesourcepost sp ON sp.source_id = m.source_id \
                 WHERE m.active AND sp.post_id IN \
                 (SELECT p.id FROM catalogue_forumpost p WHERE ",
            );
            push_search_matches(sql, search, threads);
            sql.push("))");
        }
        sql.push(")");
    }
    if let Some(author) = &filters.author {
        push_source_exists(sql, true, |sql| {
            sql.push("UPPER(a.username::text) = UPPER(")
                .push_bind(author.clone())
                .push(")");
        });
    }
    if let Some(year) = filters.year {
        // `posted_at__year`: the calendar year in Django's time zone.
        push_source_exists(sql, false, |sql| {
            sql.push("p.posted_at >= make_timestamptz(")
                .push_bind(year as i32)
                .push(", 1, 1, 0, 0, 0, ")
                .push_bind(TIME_ZONE)
                .push(") AND p.posted_at < make_timestamptz(")
                .push_bind(year as i32 + 1)
                .push(", 1, 1, 0, 0, 0, ")
                .push_bind(TIME_ZONE)
                .push(")");
        });
    }
    if let Some(category) = &filters.category {
        sql.push(
            " AND EXISTS (SELECT 1 FROM catalogue_routecategory rc \
             JOIN catalogue_category c ON c.id = rc.category_id \
             WHERE rc.route_id = r.id AND c.slug = ",
        )
        .push_bind(category.clone())
        .push(")");
    }
    for (column, operator, value) in &filters.numeric {
        // Compared as numeric, as Django compares a Decimal.
        sql.push(format_args!(" AND v.{column} {operator} CAST("))
            .push_bind(value.clone())
            .push(" AS numeric)");
    }
    if let Some(loop_status) = &filters.loop_status {
        sql.push(" AND v.loop_status = ")
            .push_bind(loop_status.clone());
    }
    if let Some(thread) = filters.thread {
        // `primary_thread_id`: the primary post's thread, else the earliest post's.
        sql.push(
            " AND (SELECT p.thread_id FROM catalogue_routesourcepost sp \
             JOIN catalogue_routesource s ON s.id = sp.source_id \
             JOIN catalogue_forumpost p ON p.id = sp.post_id \
             WHERE s.route_id = r.id \
             ORDER BY sp.is_primary DESC, p.posted_at ASC NULLS LAST, sp.id ASC LIMIT 1) = ",
        )
        .push_bind(thread);
    }
    if let Some(source_status) = &filters.source_status {
        sql.push(
            " AND EXISTS (SELECT 1 FROM catalogue_routesource vs \
             WHERE vs.id = v.source_id AND vs.source_status = ",
        )
        .push_bind(source_status.clone())
        .push(")");
    }
    sql.push(" AND (ST_Intersects(v.normalized_geometry, ");
    push_envelope(sql, request);
    sql.push(") OR (v.normalized_geometry IS NULL AND ST_Intersects(v.simplified_geometry, ");
    push_envelope(sql, request);
    sql.push(")))");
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
    push_envelope(&mut sql, request);
    sql.push(" AND ST_Intersects(b.geometry, ");
    push_envelope(&mut sql, request);
    sql.push("))");
    if let Some(filters) = &request.filters {
        push_filters(&mut sql, request, filters);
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
