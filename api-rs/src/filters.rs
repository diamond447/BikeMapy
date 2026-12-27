//! `filter_routes` in backend/apps/api/views_routes.py, on PostgreSQL.

use sqlx::{Postgres, QueryBuilder};

use crate::params::{Rejection, decimal, integer, param, python_strip, stripped};

/// Django's `TIME_ZONE`, in which `posted_at__year` draws a year's bounds.
/// `SearchVector` over a route's titles, as `filter_routes` builds it (and as
/// migration 0005 indexes it).
pub const ROUTE_SEARCH_VECTOR: &str = "((to_tsvector('simple'::regconfig, COALESCE(r.display_title, '')) \
     || to_tsvector('simple'::regconfig, COALESCE(r.generated_title, ''))) \
     || to_tsvector('simple'::regconfig, COALESCE(r.thread_title, '')))";

pub const TIME_ZONE: &str = "Europe/Prague";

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

/// What `filter_routes` applies.
#[derive(Debug, Default, PartialEq)]
pub struct Filters {
    pub(crate) search: Option<String>,
    pub(crate) author: Option<String>,
    pub(crate) year: Option<i64>,
    pub(crate) category: Option<String>,
    /// (column, operator, decimal text) in `NUMERIC_FILTERS` order.
    pub(crate) numeric: Vec<(&'static str, &'static str, String)>,
    pub(crate) loop_status: Option<String>,
    pub(crate) thread: Option<i64>,
    pub(crate) source_status: Option<String>,
    /// west, south, east, north, when all four are given.
    pub(crate) bbox: Option<[f64; 4]>,
}

/// `MAX_SEARCH_CHARS` in views_routes.py.
pub const MAX_SEARCH_CHARS: usize = 200;

/// `filter_routes`: every filter it reads, validated in its order.
pub fn parse(query: &[(String, String)]) -> Result<Filters, Rejection> {
    let mut filters = Filters {
        search: stripped(query, "search"),
        author: stripped(query, "author"),
        ..Filters::default()
    };
    if filters
        .search
        .as_ref()
        .is_some_and(|search| search.chars().count() > MAX_SEARCH_CHARS)
    {
        return Err(Rejection::BadRequest(format!(
            "search must have at most {MAX_SEARCH_CHARS} characters"
        )));
    }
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
                .push((column, operator, python_strip(raw).to_owned()));
        }
    }
    filters.loop_status = stripped(query, "loop_status");
    if let Some(thread) = stripped(query, "thread") {
        filters.thread = Some(integer(&thread, "thread")?);
    }
    filters.source_status = stripped(query, "source_status");
    let bounds = ["west", "south", "east", "north"].map(|name| param(query, name));
    if bounds
        .iter()
        .all(|raw| raw.is_some_and(|raw| !raw.is_empty()))
    {
        let mut bbox = [0.0; 4];
        for ((slot, raw), name) in bbox
            .iter_mut()
            .zip(bounds)
            .zip(["west", "south", "east", "north"])
        {
            *slot = decimal(raw.unwrap_or_default(), name)?;
        }
        filters.bbox = Some(bbox);
    }
    Ok(filters)
}

pub fn push_envelope(sql: &mut QueryBuilder<'_, Postgres>, [west, south, east, north]: [f64; 4]) {
    sql.push("ST_MakeEnvelope(")
        .push_bind(west)
        .push(", ")
        .push_bind(south)
        .push(", ")
        .push_bind(east)
        .push(", ")
        .push_bind(north)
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
        .push(
            " OR catalogue_contains_words(COALESCE(t.title, '') || ' ' \
             || COALESCE(t.locality, ''), ",
        )
        .push_bind(search.to_owned())
        .push("))");
    } else {
        sql.push(
            "p.author_id IN (SELECT a.id FROM catalogue_forumauthor a WHERE \
             to_tsvector('simple'::regconfig, COALESCE(a.username, '')) \
             @@ websearch_to_tsquery('simple'::regconfig, ",
        )
        .push_bind(search.to_owned())
        .push(") OR a.username % ")
        .push_bind(search.to_owned())
        .push(" OR catalogue_contains_words(COALESCE(a.username, ''), ")
        .push_bind(search.to_owned())
        .push("))");
    }
}

/// `filter_routes` on PostgreSQL, as predicates on route `r` and its current
/// approved version `v`. Same expressions as Django, so the same indexes serve.
pub fn push_filters(sql: &mut QueryBuilder<'_, Postgres>, filters: &Filters) {
    if let Some(search) = &filters.search {
        sql.push(format_args!(
            " AND ({ROUTE_SEARCH_VECTOR} @@ websearch_to_tsquery('simple'::regconfig, "
        ))
        .push_bind(search.clone())
        .push(") OR r.display_title % ")
        .push_bind(search.clone())
        .push(" OR r.generated_title % ")
        .push_bind(search.clone())
        // Half-typed words and words without accents (migration 0011).
        .push(
            " OR catalogue_contains_words(COALESCE(r.display_title, '') || ' ' \
             || COALESCE(r.generated_title, '') || ' ' || COALESCE(r.thread_title, ''), ",
        )
        .push_bind(search.clone())
        .push(")");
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
    if let Some(bbox) = filters.bbox {
        sql.push(" AND ST_Intersects(v.normalized_geometry, ");
        push_envelope(sql, bbox);
        sql.push(")");
    }
}
