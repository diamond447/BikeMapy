//! `GET /api/v1/routes/threads/`: routes grouped by their forum thread.
//!
//! Mirrors `RouteThreadListView` on PostgreSQL: every `filter_routes` filter,
//! `near` ordering, DRF page-number pagination and `RouteThreadGroupSerializer`.

use std::collections::HashMap;

use serde::Serialize;
use serde_json::value::RawValue;
use sqlx::{PgPool, Postgres, QueryBuilder};
use uuid::Uuid;

use crate::filters::{self, Filters, push_filters};
use crate::pagination::{self, Page};
use crate::params::{Rejection, param};
use crate::summary;

#[derive(Debug, PartialEq)]
pub struct Request {
    /// longitude, latitude
    near: Option<(f64, f64)>,
    filters: Filters,
}

/// `near_point`: `longitude,latitude` inside the world.
fn near_point(query: &[(String, String)]) -> Result<Option<(f64, f64)>, Rejection> {
    let raw = param(query, "near").unwrap_or_default().trim();
    if raw.is_empty() {
        return Ok(None);
    }
    let parts: Vec<&str> = raw.split(',').collect();
    let malformed = || Rejection::BadRequest("near must be 'longitude,latitude'".into());
    let [longitude, latitude] = parts.as_slice() else {
        return Err(malformed());
    };
    let longitude: f64 = longitude.trim().parse().map_err(|_| malformed())?;
    let latitude: f64 = latitude.trim().parse().map_err(|_| malformed())?;
    if !((-180.0..=180.0).contains(&longitude) && (-90.0..=90.0).contains(&latitude)) {
        return Err(Rejection::BadRequest("near is outside the world".into()));
    }
    Ok(Some((longitude, latitude)))
}

/// `near` first, then the filters, as `groups()` reads them.
pub fn parse(query: &[(String, String)]) -> Result<Request, Rejection> {
    let near = near_point(query)?;
    Ok(Request {
        near,
        filters: filters::parse(query)?,
    })
}

/// One row per filtered route, with the thread `primary_thread_id` picks.
struct Row {
    id: Uuid,
    updated: i64,
    distance_cents: Option<i64>,
    xmin: Option<f64>,
    ymin: Option<f64>,
    xmax: Option<f64>,
    ymax: Option<f64>,
    near: Option<f64>,
    thread_id: i64,
}

fn build_query(request: &Request) -> QueryBuilder<'_, Postgres> {
    let mut sql = QueryBuilder::new(
        "WITH routes AS (\
         SELECT r.id, (extract(epoch FROM r.updated_at) * 1000000)::bigint AS updated, \
                (v.distance_m * 100)::bigint AS distance_cents, \
                ST_XMin(v.simplified_geometry) AS xmin, ST_YMin(v.simplified_geometry) AS ymin, \
                ST_XMax(v.simplified_geometry) AS xmax, ST_YMax(v.simplified_geometry) AS ymax, ",
    );
    match request.near {
        // `with_nearness`: planar distance in degrees, enough to order by.
        Some((longitude, latitude)) => {
            sql.push("ST_Distance(v.simplified_geometry, ST_SetSRID(ST_MakePoint(")
                .push_bind(longitude)
                .push(", ")
                .push_bind(latitude)
                .push("), 4326)) AS near");
        }
        None => {
            sql.push("NULL::float8 AS near");
        }
    }
    sql.push(
        " FROM catalogue_route r \
         JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id \
         WHERE r.lifecycle = 'published' AND r.current_approved_version_id IS NOT NULL",
    );
    push_filters(&mut sql, &request.filters);
    // `_primary_threads`: one sorted pass over the links, not a subquery per route.
    sql.push(
        "), threads AS (\
         SELECT DISTINCT ON (s.route_id) s.route_id, p.thread_id::bigint AS thread_id \
         FROM catalogue_routesourcepost sp \
         JOIN catalogue_routesource s ON s.id = sp.source_id \
         JOIN catalogue_forumpost p ON p.id = sp.post_id \
         WHERE s.route_id IN (SELECT id FROM routes) \
         ORDER BY s.route_id, sp.is_primary DESC, p.posted_at ASC NULLS LAST, sp.id) \
         SELECT routes.*, threads.thread_id FROM routes \
         JOIN threads ON threads.route_id = routes.id ORDER BY routes.id",
    );
    sql
}

struct Group {
    thread_id: i64,
    route_ids: Vec<Uuid>,
    latest: i64,
    min_distance: Option<i64>,
    max_distance: Option<i64>,
    extent: Option<[f64; 4]>,
    nearest: Option<f64>,
}

/// `groups()`: thread groups, nearest first with `near`, else latest first.
fn group(rows: Vec<Row>, near: bool) -> Vec<Group> {
    let mut groups: Vec<Group> = Vec::new();
    let mut index: HashMap<i64, usize> = HashMap::new();
    for row in rows {
        let slot = *index.entry(row.thread_id).or_insert_with(|| {
            groups.push(Group {
                thread_id: row.thread_id,
                route_ids: Vec::new(),
                latest: row.updated,
                min_distance: None,
                max_distance: None,
                extent: None,
                nearest: None,
            });
            groups.len() - 1
        });
        let group = &mut groups[slot];
        group.route_ids.push(row.id);
        group.latest = group.latest.max(row.updated);
        if let Some(distance) = row.distance_cents {
            group.min_distance = Some(group.min_distance.map_or(distance, |d| d.min(distance)));
            group.max_distance = Some(group.max_distance.map_or(distance, |d| d.max(distance)));
        }
        if let (Some(xmin), Some(ymin), Some(xmax), Some(ymax)) =
            (row.xmin, row.ymin, row.xmax, row.ymax)
        {
            group.extent = Some(match group.extent {
                None => [xmin, ymin, xmax, ymax],
                Some([w, s, e, n]) => [w.min(xmin), s.min(ymin), e.max(xmax), n.max(ymax)],
            });
        }
        if let Some(distance) = row.near {
            group.nearest = Some(group.nearest.map_or(distance, |d| d.min(distance)));
        }
    }
    // Stable sorts, as Python's: ties keep the rows' (id) order.
    if near {
        groups.sort_by(|a, b| match (a.nearest, b.nearest) {
            (Some(a), Some(b)) => a.total_cmp(&b),
            (a, b) => a.is_none().cmp(&b.is_none()),
        });
    } else {
        groups.sort_by_key(|group| std::cmp::Reverse(group.latest));
    }
    groups
}

/// DRF's `DecimalField(decimal_places=2)` as a string.
fn decimal_text(cents: i64) -> String {
    let sign = if cents < 0 { "-" } else { "" };
    let cents = cents.unsigned_abs();
    format!("{sign}{}.{:02}", cents / 100, cents % 100)
}

#[derive(Serialize)]
struct Thread {
    id: i64,
    title: String,
    url: String,
}

#[derive(Serialize)]
struct GroupOut {
    thread: Option<Thread>,
    route_count: usize,
    min_distance_m: Option<String>,
    max_distance_m: Option<String>,
    bounds: Option<[f64; 4]>,
    route: Option<Box<RawValue>>,
}

#[derive(Serialize)]
pub struct Response {
    count: usize,
    next: Option<String>,
    previous: Option<String>,
    results: Vec<GroupOut>,
    route_count: usize,
}

pub enum Failure {
    Rejected(Rejection),
    Database(sqlx::Error),
}

impl From<sqlx::Error> for Failure {
    fn from(error: sqlx::Error) -> Self {
        Self::Database(error)
    }
}

pub async fn query(
    pool: &PgPool,
    request: &Request,
    query: &[(String, String)],
    raw_query: &str,
    base: &str,
) -> Result<Response, Failure> {
    type Columns = (
        Uuid,
        i64,
        Option<i64>,
        Option<f64>,
        Option<f64>,
        Option<f64>,
        Option<f64>,
        Option<f64>,
        i64,
    );
    let rows: Vec<Row> = build_query(request)
        .build_query_as::<Columns>()
        .fetch_all(pool)
        .await?
        .into_iter()
        .map(
            |(id, updated, distance_cents, xmin, ymin, xmax, ymax, near, thread_id)| Row {
                id,
                updated,
                distance_cents,
                xmin,
                ymin,
                xmax,
                ymax,
                near,
                thread_id,
            },
        )
        .collect();
    let groups = group(rows, request.near.is_some());
    let page: Page = pagination::paginate(query, groups.len()).map_err(Failure::Rejected)?;
    let shown = &groups[page.items.clone()];
    let thread_ids: Vec<i64> = shown.iter().map(|group| group.thread_id).collect();
    let mut threads: HashMap<i64, Thread> = sqlx::query_as::<_, (i64, String, String)>(
        "SELECT id::bigint AS id, title, url FROM catalogue_forumthread WHERE id = ANY($1)",
    )
    .bind(&thread_ids)
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|(id, title, url)| (id, Thread { id, title, url }))
    .collect();
    let single: Vec<Uuid> = shown
        .iter()
        .filter(|group| group.route_ids.len() == 1)
        .map(|group| group.route_ids[0])
        .collect();
    let mut routes = summary::summaries(pool, &single).await?;
    let results = shown
        .iter()
        .map(|group| GroupOut {
            thread: threads.remove(&group.thread_id),
            route_count: group.route_ids.len(),
            min_distance_m: group.min_distance.map(decimal_text),
            max_distance_m: group.max_distance.map(decimal_text),
            bounds: group.extent,
            route: if group.route_ids.len() == 1 {
                routes.remove(&group.route_ids[0])
            } else {
                None
            },
        })
        .collect();
    let (next, previous) = pagination::links(base, raw_query, &page);
    Ok(Response {
        count: groups.len(),
        next,
        previous,
        results,
        route_count: groups.iter().map(|group| group.route_ids.len()).sum(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn query(raw: &str) -> Vec<(String, String)> {
        form_urlencoded::parse(raw.as_bytes())
            .into_owned()
            .collect()
    }

    fn bad(detail: &str) -> Result<Request, Rejection> {
        Err(Rejection::BadRequest(detail.into()))
    }

    #[test]
    fn near_is_checked_before_the_filters() {
        let malformed = "near must be 'longitude,latitude'";
        assert_eq!(parse(&query("near=16.6&year=x")), bad(malformed));
        assert_eq!(parse(&query("near=a,b")), bad(malformed));
        assert_eq!(parse(&query("near=1,2,3")), bad(malformed));
        assert_eq!(
            parse(&query("near=181,0")),
            bad("near is outside the world")
        );
        assert_eq!(
            parse(&query("near=nan,0")),
            bad("near is outside the world")
        );
        assert_eq!(
            parse(&query("near=+16.6,%2049.2%20&year=x")),
            bad("year must be an integer")
        );
        assert_eq!(
            parse(&query("near=%20&west=a&south=1&east=2&north=3")),
            bad("west must be a decimal number")
        );
        // Filters apply without one of the viewport's filter names.
        let request = parse(&query("loop_status=loop&near=16.6,49.2")).unwrap();
        assert_eq!(request.near, Some((16.6, 49.2)));
    }

    fn row(id: u128, thread_id: i64, updated: i64, cents: Option<i64>, near: Option<f64>) -> Row {
        Row {
            id: Uuid::from_u128(id),
            updated,
            distance_cents: cents,
            xmin: Some(id as f64),
            ymin: Some(0.0),
            xmax: Some(id as f64 + 1.0),
            ymax: Some(1.0),
            near,
            thread_id,
        }
    }

    #[test]
    fn groups_aggregate_and_sort_like_python() {
        let rows = vec![
            row(1, 10, 100, Some(500), Some(3.0)),
            row(2, 20, 300, None, None),
            row(3, 10, 200, Some(150), Some(1.0)),
            row(4, 30, 50, Some(99), Some(2.0)),
        ];
        let latest: Vec<i64> = group(rows, false).iter().map(|g| g.thread_id).collect();
        assert_eq!(latest, [20, 10, 30]);
        let rows = vec![
            row(1, 10, 100, Some(500), Some(3.0)),
            row(2, 20, 300, None, None),
            row(3, 10, 200, Some(150), Some(1.0)),
            row(4, 30, 50, Some(99), Some(2.0)),
        ];
        let nearest = group(rows, true);
        let order: Vec<i64> = nearest.iter().map(|g| g.thread_id).collect();
        assert_eq!(order, [10, 30, 20]);
        let ten = &nearest[0];
        assert_eq!((ten.min_distance, ten.max_distance), (Some(150), Some(500)));
        assert_eq!(ten.extent, Some([1.0, 0.0, 4.0, 1.0]));
        assert_eq!(ten.latest, 200);
        assert_eq!(nearest[2].min_distance, None);
    }

    #[test]
    fn decimals_keep_two_places() {
        assert_eq!(decimal_text(1_800_050), "18000.50");
        assert_eq!(decimal_text(7), "0.07");
        assert_eq!(decimal_text(-50), "-0.50");
    }
}
