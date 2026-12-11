//! `GET /api/v1/routes/`: the paginated route list.
//!
//! Mirrors `RouteListView` on PostgreSQL: every `filter_routes` filter, its
//! ordering (search rank, then `near`, then the latest update) and DRF
//! page-number pagination over `RouteSummarySerializer`.

use serde::Serialize;
use serde_json::value::RawValue;
use sqlx::{PgPool, Postgres, QueryBuilder};
use uuid::Uuid;

use crate::filters::{self, Filters, ROUTE_SEARCH_VECTOR, push_filters};
use crate::pagination;
use crate::params::{Failure, Rejection, near_point};
use crate::summary;

#[derive(Debug, PartialEq)]
pub struct Request {
    filters: Filters,
    /// longitude, latitude; only read without a search, as Django reads it.
    near: Option<(f64, f64)>,
}

/// `get_queryset`: the filters first; `near` only when there is no search.
pub fn parse(query: &[(String, String)]) -> Result<Request, Rejection> {
    let filters = filters::parse(query)?;
    let near = if filters.search.is_none() {
        near_point(query)?
    } else {
        None
    };
    Ok(Request { filters, near })
}

fn filtered<'a>(select: &str, request: &'a Request) -> QueryBuilder<'a, Postgres> {
    let mut sql = QueryBuilder::new(select);
    sql.push(
        " FROM catalogue_route r \
         JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id \
         WHERE r.lifecycle = 'published' AND r.current_approved_version_id IS NOT NULL",
    );
    push_filters(&mut sql, &request.filters);
    sql
}

/// One page of ids in the list's order.
fn page_query(request: &Request, limit: i64, offset: i64) -> QueryBuilder<'_, Postgres> {
    let mut sql = filtered("SELECT r.id", request);
    sql.push(" ORDER BY ");
    if let Some(search) = &request.filters.search {
        // `SearchRank` of the same vector the search matched.
        sql.push(format_args!(
            "ts_rank({ROUTE_SEARCH_VECTOR}, websearch_to_tsquery('simple'::regconfig, "
        ))
        .push_bind(search.clone())
        .push(")) DESC, ");
    } else if let Some((longitude, latitude)) = request.near {
        // `with_nearness`: planar distance in degrees, enough to order by.
        sql.push("ST_Distance(v.simplified_geometry, ST_SetSRID(ST_MakePoint(")
            .push_bind(longitude)
            .push(", ")
            .push_bind(latitude)
            .push("), 4326)) ASC NULLS LAST, ");
    }
    sql.push("r.updated_at DESC, r.id ASC LIMIT ")
        .push_bind(limit)
        .push(" OFFSET ")
        .push_bind(offset);
    sql
}

#[derive(Serialize)]
pub struct Response {
    count: usize,
    next: Option<String>,
    previous: Option<String>,
    results: Vec<Box<RawValue>>,
}

pub async fn query(
    pool: &PgPool,
    request: &Request,
    query: &[(String, String)],
    raw_query: &str,
    base: &str,
) -> Result<Response, Failure> {
    let (count,): (i64,) = filtered("SELECT count(*)", request)
        .build_query_as()
        .fetch_one(pool)
        .await?;
    let count = count as usize;
    let page = pagination::paginate(query, count).map_err(Failure::Rejected)?;
    let ids: Vec<Uuid> = if page.items.is_empty() {
        Vec::new()
    } else {
        page_query(request, page.items.len() as i64, page.items.start as i64)
            .build_query_scalar()
            .fetch_all(pool)
            .await?
    };
    let mut summaries = summary::summaries(pool, &ids).await?;
    let results = ids.iter().filter_map(|id| summaries.remove(id)).collect();
    let (next, previous) = pagination::links(base, raw_query, &page);
    Ok(Response {
        count,
        next,
        previous,
        results,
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

    #[test]
    fn near_is_read_after_the_filters_and_only_without_a_search() {
        assert_eq!(
            parse(&query("near=x&year=x")),
            Err(Rejection::BadRequest("year must be an integer".into()))
        );
        assert_eq!(
            parse(&query("near=x")),
            Err(Rejection::BadRequest(
                "near must be 'longitude,latitude'".into()
            ))
        );
        let searched = parse(&query("near=x&search=okruh")).unwrap();
        assert_eq!(searched.near, None);
        assert_eq!(
            parse(&query("near=16.6,49.2")).unwrap().near,
            Some((16.6, 49.2))
        );
    }
}
