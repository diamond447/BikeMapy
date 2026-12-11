//! `RouteSummarySerializer` (a route as the lists render it) and
//! `RouteSerializer` (the detail), built as JSON by PostgreSQL in one query.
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

/// The detail's own fields, after `sources`: variants and the geometry.
/// `$2` asks for the geometry.
const DETAIL_VARIANTS_GEOMETRY: &str = "\
    'variants', COALESCE((\
        SELECT json_agg(json_build_object(\
            'id', o.id, 'slug', o.slug, \
            'title', COALESCE(NULLIF(o.admin_title_override, ''), NULLIF(o.display_title, ''), \
                              o.generated_title), \
            'similarity_score', x.score::text) ORDER BY x.side, x.rel_id) \
        FROM (\
            SELECT DISTINCT ON (pair.other) pair.* FROM (\
                SELECT 0 AS side, sr.id AS rel_id, sr.route_b_id AS other, \
                       sr.similarity_score AS score \
                FROM catalogue_similarityrelationship sr \
                WHERE sr.route_a_id = r.id AND sr.relationship_type = 'variant' \
                UNION ALL \
                SELECT 1, sr.id, sr.route_a_id, sr.similarity_score \
                FROM catalogue_similarityrelationship sr \
                WHERE sr.route_b_id = r.id AND sr.relationship_type = 'variant'\
            ) pair \
            JOIN catalogue_route public_other ON public_other.id = pair.other \
             AND public_other.lifecycle = 'published' \
             AND public_other.current_approved_version_id IS NOT NULL \
            ORDER BY pair.other, pair.side, pair.rel_id\
        ) x \
        JOIN catalogue_route o ON o.id = x.other), '[]'::json), \
    'geometry', CASE WHEN $2 THEN ST_AsGeoJSON(v.normalized_geometry, 15, 0)::json END, ";

/// After `reviewed`: the profile (`null` when empty, as `profile or None`) and
/// the GPX link, `$3` being the absolute `/api/v1/routes/` base.
const DETAIL_PROFILE_GPX: &str = "\
    'elevation_profile', CASE WHEN v.elevation_profile IS NULL OR v.elevation_profile IN \
        ('[]'::jsonb, '{}'::jsonb, 'null'::jsonb, '0'::jsonb, '\"\"'::jsonb, 'false'::jsonb) \
        THEN NULL ELSE v.elevation_profile::json END, \
    'gpx_download_url', CASE WHEN v.original_gpx_storage_key <> '' \
        THEN $3 || r.id::text || '/gpx/' END, ";

/// The routes `condition` selects, each as a summary or (with `detail`) the
/// full detail.
fn route_query(detail: bool, condition: &str) -> String {
    let (variants_geometry, profile_gpx) = if detail {
        (DETAIL_VARIANTS_GEOMETRY, DETAIL_PROFILE_GPX)
    } else {
        ("", "")
    };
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
            {variants_geometry}\
            'reviewed', COALESCE((\
                SELECT d.metadata -> 'technical_validity' = 'true'::jsonb \
                   AND d.metadata -> 'source_context' = 'true'::jsonb \
                   AND d.metadata -> 'content_suitability' = 'true'::jsonb \
                FROM catalogue_moderationdecision d \
                WHERE d.route_id = r.id AND d.action = 'review' \
                ORDER BY d.created_at DESC, d.id DESC LIMIT 1), false), \
            {profile_gpx}\
            'created_at', {created}, \
            'updated_at', {updated})::text \
         FROM catalogue_route r \
         JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id \
         JOIN catalogue_routesource vs ON vs.id = v.source_id \
         WHERE {condition}",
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
    let rows: Vec<(Uuid, String)> = sqlx::query_as(&route_query(false, "r.id = ANY($1)"))
        .bind(ids)
        .fetch_all(pool)
        .await?;
    rows.into_iter()
        .map(|(id, json)| raw_json(&json).map(|json| (id, json)))
        .collect()
}

/// PostgreSQL's JSON text without the spaces it puts around `:` and `,` (and
/// inside jsonb values), so bodies, and their ETags, are byte for byte DRF's.
pub fn compact_json(text: &str) -> String {
    let mut compact = String::with_capacity(text.len());
    let (mut in_string, mut escaped) = (false, false);
    for c in text.chars() {
        if in_string {
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                in_string = false;
            }
        } else if c == '"' {
            in_string = true;
        } else if matches!(c, ' ' | '\t' | '\n' | '\r') {
            continue;
        }
        compact.push(c);
    }
    compact
}

/// JSON text from PostgreSQL, compacted.
pub fn raw_json(text: &str) -> sqlx::Result<Box<RawValue>> {
    RawValue::from_string(compact_json(text)).map_err(|e| sqlx::Error::Decode(e.into()))
}

/// JSON text with a GeoJSON geometry from PostgreSQL, compacted and with its
/// coordinates written as Django writes them: GeoDjango's `geojson` goes
/// through `json.loads`, so DRF renders every coordinate as a Python float.
pub fn raw_geojson(text: &str) -> sqlx::Result<Box<RawValue>> {
    RawValue::from_string(python_floats(&compact_json(text), false))
        .map_err(|e| sqlx::Error::Decode(e.into()))
}

/// Rewrites the numbers inside every `"coordinates"` array of compact JSON
/// with [`python_repr`], or only those with a fraction or exponent when
/// `keep_integers` (what `json.loads` reads as `int`); strings and other
/// numbers stay as they are.
pub fn python_floats(text: &str, keep_integers: bool) -> String {
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len() + text.len() / 8);
    let (mut i, mut depth, mut pending) = (0, 0usize, false);
    while i < bytes.len() {
        let b = bytes[i];
        if b == b'"' {
            let start = i;
            i += 1;
            while i < bytes.len() {
                match bytes[i] {
                    b'\\' => i += 2,
                    b'"' => break,
                    _ => i += 1,
                }
            }
            let end = (i + 1).min(bytes.len());
            out.push_str(&text[start..end]);
            pending = depth == 0 && &text[start..end] == "\"coordinates\"";
            i = end;
            continue;
        }
        if pending && b == b':' {
            out.push(':');
            i += 1;
            continue;
        }
        if pending && b == b'[' {
            depth = 1;
            pending = false;
            out.push('[');
            i += 1;
            continue;
        }
        pending = false;
        if depth > 0 {
            match b {
                b'[' => depth += 1,
                b']' => depth -= 1,
                b'-' | b'0'..=b'9' => {
                    let start = i;
                    while i < bytes.len()
                        && matches!(bytes[i], b'0'..=b'9' | b'-' | b'+' | b'.' | b'e' | b'E')
                    {
                        i += 1;
                    }
                    let token = &text[start..i];
                    if keep_integers && !token.contains(['.', 'e', 'E']) {
                        out.push_str(token);
                        continue;
                    }
                    match token.parse::<f64>() {
                        Ok(number) if number.is_finite() => out.push_str(&python_repr(number)),
                        _ => out.push_str(token),
                    }
                    continue;
                }
                _ => {}
            }
        }
        out.push(char::from(b));
        i += 1;
    }
    out
}

/// Python's `repr(float)`: the shortest round-trip digits, fixed notation for
/// exponents from -4 to 15 (always with a fraction), scientific otherwise.
pub fn python_repr(number: f64) -> String {
    if number == 0.0 {
        return if number.is_sign_negative() {
            "-0.0"
        } else {
            "0.0"
        }
        .to_owned();
    }
    let scientific = format!("{:e}", number.abs());
    let (mantissa, exponent) = scientific.split_once('e').unwrap_or((&scientific, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    let digits: String = mantissa.chars().filter(char::is_ascii_digit).collect();
    let sign = if number < 0.0 { "-" } else { "" };
    if (-4..16).contains(&exponent) {
        if exponent >= 0 {
            let point = usize::try_from(exponent).unwrap_or(0) + 1;
            if digits.len() <= point {
                format!("{sign}{digits}{}.0", "0".repeat(point - digits.len()))
            } else {
                format!("{sign}{}.{}", &digits[..point], &digits[point..])
            }
        } else {
            let zeros = usize::try_from(-exponent - 1).unwrap_or(0);
            format!("{sign}0.{}{digits}", "0".repeat(zeros))
        }
    } else {
        let fraction = if digits.len() > 1 {
            format!(".{}", &digits[1..])
        } else {
            String::new()
        };
        let exponent_sign = if exponent < 0 { '-' } else { '+' };
        format!(
            "{sign}{}{fraction}e{exponent_sign}{:02}",
            &digits[..1],
            exponent.abs()
        )
    }
}

/// How the detail finds its route.
pub enum Lookup {
    Id(Uuid),
    Slug(String),
}

/// `RouteDetailView`: a published route with an approved version, or `None`.
pub async fn detail(
    pool: &PgPool,
    lookup: &Lookup,
    include_geometry: bool,
    routes_base: &str,
) -> sqlx::Result<Option<Box<RawValue>>> {
    const PUBLIC: &str = "r.lifecycle = 'published' AND r.current_approved_version_id IS NOT NULL";
    let query = match lookup {
        Lookup::Id(_) => route_query(true, &format!("{PUBLIC} AND r.id = $1")),
        Lookup::Slug(_) => route_query(true, &format!("{PUBLIC} AND r.slug = $1")),
    };
    let query = sqlx::query_as::<_, (Uuid, String)>(&query);
    let query = match lookup {
        Lookup::Id(id) => query.bind(*id),
        Lookup::Slug(slug) => query.bind(slug.clone()),
    };
    let row = query
        .bind(include_geometry)
        .bind(routes_base)
        .fetch_optional(pool)
        .await?;
    row.map(|(_, json)| {
        if include_geometry {
            raw_geojson(&json)
        } else {
            raw_json(&json)
        }
    })
    .transpose()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats_render_as_python_repr() {
        for (number, text) in [
            (16.0, "16.0"),
            (50.057985, "50.057985"),
            (-0.5, "-0.5"),
            (1e-5, "1e-05"),
            (0.0001, "0.0001"),
            (1.5e-7, "1.5e-07"),
            (1e16, "1e+16"),
            (123_456_789_012_345.0, "123456789012345.0"),
            (1.234_567_890_123_456_8e17, "1.2345678901234568e+17"),
            (-0.0, "-0.0"),
            (0.1 + 0.2, "0.30000000000000004"),
        ] {
            assert_eq!(python_repr(number), text, "{number}");
        }
    }

    #[test]
    fn only_coordinates_are_rewritten() {
        let text = r#"{"t":"a\"coordinates\":[1]","n":5,"geometry":{"type":"LineString","coordinates":[[16,50.5],[0.00001,-3]]},"coordinates":null}"#;
        assert_eq!(
            python_floats(text, false),
            r#"{"t":"a\"coordinates\":[1]","n":5,"geometry":{"type":"LineString","coordinates":[[16.0,50.5],[1e-05,-3.0]]},"coordinates":null}"#
        );
        assert_eq!(
            python_floats(r#"{"coordinates":[[16,0.00001]]}"#, true),
            r#"{"coordinates":[[16,1e-05]]}"#
        );
    }

    #[test]
    fn json_is_compacted_outside_strings() {
        let text =
            "{\"id\" : \"a b\", \"p\" : [{\"d\": 1.5, \"e\": \"x \\\" , y\"}], \"t\" : \"\\\\\"}";
        assert_eq!(
            compact_json(text),
            "{\"id\":\"a b\",\"p\":[{\"d\":1.5,\"e\":\"x \\\" , y\"}],\"t\":\"\\\\\"}"
        );
    }
}
