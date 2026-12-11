//! `SelectedRouteView`: one public route with its full normalized geometry.

use serde_json::value::RawValue;
use sqlx::PgPool;
use uuid::Uuid;

/// What `query_selected_route` finds for `route_id`.
pub enum Selected {
    Found(Box<RawValue>),
    /// The `ValidationError` message, rendered as Django's `str(exc)` does.
    Missing(&'static str),
}

const QUERY: &str = "\
    SELECT r.id, json_build_object(\
        'id', r.id, \
        'slug', r.slug, \
        'title', COALESCE(NULLIF(r.admin_title_override, ''), NULLIF(r.display_title, ''), \
                          r.generated_title), \
        'geometry', ST_AsGeoJSON(v.normalized_geometry, 15, 0)::json)::text, \
        v.normalized_geometry IS NOT NULL \
    FROM catalogue_route r \
    JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id \
    WHERE r.lifecycle = 'published' AND r.id = $1";

pub async fn route(pool: &PgPool, id: Uuid) -> sqlx::Result<Selected> {
    let row: Option<(Uuid, String, bool)> =
        sqlx::query_as(QUERY).bind(id).fetch_optional(pool).await?;
    Ok(match row {
        None => Selected::Missing("['public route was not found']"),
        Some((_, _, false)) => Selected::Missing("['public route has no geometry']"),
        Some((_, json, true)) => {
            Selected::Found(RawValue::from_string(json).map_err(|e| sqlx::Error::Decode(e.into()))?)
        }
    })
}
