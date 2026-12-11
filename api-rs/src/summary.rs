//! `RouteSummarySerializer`: a route as the list renders it, built as JSON by
//! PostgreSQL in one query for many routes.
//!
//! Timestamps render like DRF's `DateTimeField`: ISO 8601 in Django's
//! `TIME_ZONE`, which the pool sets as the session time zone.

use std::collections::HashMap;

use serde_json::value::RawValue;
use sqlx::PgPool;
use uuid::Uuid;

/// Python's `datetime.isoformat()`: microseconds only when there are any.
fn iso(column: &str) -> String {
    format!(
        "(to_char({column}, 'YYYY-MM-DD\"T\"HH24:MI:SS') \
         || CASE WHEN date_part('microseconds', {column})::bigint % 1000000 = 0 THEN '' \
            ELSE to_char({column}, '.US') END \
         || to_char({column}, 'TZH:TZM'))"
    )
}

fn summary_query() -> String {
    format!(
        "SELECT r.id, json_build_object(\
            'id', r.id, \
            'slug', r.slug, \
            'title', COALESCE(NULLIF(r.admin_title_override, ''), NULLIF(r.display_title, ''), \
                              r.generated_title), \
            'categories', COALESCE((\
                SELECT json_agg(json_build_object(\
                    'slug', c.slug, 'name', c.name, 'description', c.description) \
                    ORDER BY c.name, c.id) \
                FROM catalogue_routecategory rc \
                JOIN catalogue_category c ON c.id = rc.category_id \
                WHERE rc.route_id = r.id), '[]'::json), \
            'distance_m', v.distance_m::text, \
            'ascent_m', v.ascent_m::text, \
            'descent_m', v.descent_m::text, \
            'loop_status', v.loop_status, \
            'source_status', COALESCE(vs.source_status, 'unknown'), \
            'sources', COALESCE((\
                SELECT json_agg(json_build_object(\
                    'mapy_url', s.mapy_url, \
                    'title', s.source_title, \
                    'status', s.source_status, \
                    'last_checked_at', {checked}, \
                    'last_successful_check_at', {succeeded}, \
                    'posts', COALESCE((\
                        SELECT json_agg(json_build_object(\
                            'url', p.url, 'thread_title', t.title, 'thread_url', t.url, \
                            'author', a.username, 'posted_at', {posted}) \
                            ORDER BY p.posted_at, p.id) \
                        FROM catalogue_routesourcepost sp \
                        JOIN catalogue_forumpost p ON p.id = sp.post_id \
                        JOIN catalogue_forumthread t ON t.id = p.thread_id \
                        LEFT JOIN catalogue_forumauthor a ON a.id = p.author_id \
                        WHERE sp.source_id = s.id), '[]'::json)) \
                    ORDER BY linked.rank, linked.ord) \
                FROM (\
                    SELECT 0 AS rank, d.id AS ord, d.id AS source_id \
                    FROM catalogue_routesource d WHERE d.route_id = r.id \
                    UNION ALL \
                    SELECT 1, m.id, m.source_id FROM catalogue_routesourcemerge m \
                    WHERE m.canonical_route_id = r.id AND m.active \
                      AND NOT EXISTS (SELECT 1 FROM catalogue_routesource d \
                                      WHERE d.id = m.source_id AND d.route_id = r.id)\
                ) linked \
                JOIN catalogue_routesource s ON s.id = linked.source_id), '[]'::json), \
            'reviewed', COALESCE((\
                SELECT d.metadata -> 'technical_validity' = 'true'::jsonb \
                   AND d.metadata -> 'source_context' = 'true'::jsonb \
                   AND d.metadata -> 'content_suitability' = 'true'::jsonb \
                FROM catalogue_moderationdecision d \
                WHERE d.route_id = r.id AND d.action = 'review' \
                ORDER BY d.created_at DESC, d.id DESC LIMIT 1), false), \
            'created_at', {created}, \
            'updated_at', {updated})::text \
         FROM catalogue_route r \
         JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id \
         JOIN catalogue_routesource vs ON vs.id = v.source_id \
         WHERE r.id = ANY($1)",
        checked = iso("s.last_checked_at"),
        succeeded = iso("s.last_successful_check_at"),
        posted = iso("p.posted_at"),
        created = iso("r.created_at"),
        updated = iso("r.updated_at"),
    )
}

/// The summaries of `ids` that are routes with an approved version.
pub async fn summaries(pool: &PgPool, ids: &[Uuid]) -> sqlx::Result<HashMap<Uuid, Box<RawValue>>> {
    if ids.is_empty() {
        return Ok(HashMap::new());
    }
    let rows: Vec<(Uuid, String)> = sqlx::query_as(&summary_query())
        .bind(ids)
        .fetch_all(pool)
        .await?;
    rows.into_iter()
        .map(|(id, json)| {
            RawValue::from_string(json)
                .map(|json| (id, json))
                .map_err(|e| sqlx::Error::Decode(e.into()))
        })
        .collect()
}
