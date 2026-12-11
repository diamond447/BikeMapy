//! `RouteGpxDownloadView`: the original GPX of a public route, from the media
//! volume Django writes to (mounted read-only here).

use std::path::{Path, PathBuf};

use sqlx::PgPool;
use uuid::Uuid;

/// Django's `MEDIA_ROOT` and `GPX_INTERNAL_REDIRECT`.
#[derive(Clone, Debug)]
pub struct Storage {
    pub media_root: PathBuf,
    pub internal_redirect: bool,
}

pub enum Download {
    /// No published route with an approved version: `get_object_or_404`.
    NoRoute,
    /// "GPX download is unavailable."
    Unavailable,
    /// Hand the file to nginx's internal `/_protected_gpx/` location.
    Redirect {
        location: String,
        disposition: String,
    },
    File {
        body: Vec<u8>,
        disposition: String,
    },
}

pub async fn download(pool: &PgPool, storage: &Storage, id: Uuid) -> sqlx::Result<Download> {
    let row: Option<(String, Option<String>)> = sqlx::query_as(
        "SELECT r.slug, v.original_gpx_storage_key \
         FROM catalogue_route r \
         JOIN catalogue_routeversion v ON v.id = r.current_approved_version_id \
         WHERE r.lifecycle = 'published' AND r.id = $1",
    )
    .bind(id)
    .fetch_optional(pool)
    .await?;
    let Some((slug, key)) = row else {
        return Ok(Download::NoRoute);
    };
    let key = key.unwrap_or_default();
    if key.is_empty() || !safe_key(&key) || !exists(&storage.media_root.join(&key)).await {
        return Ok(Download::Unavailable);
    }
    if storage.internal_redirect {
        return Ok(Download::Redirect {
            location: format!("/_protected_gpx/{}", quote(&key)),
            // Django formats this one itself.
            disposition: format!("attachment; filename=\"{slug}.gpx\""),
        });
    }
    Ok(match tokio::fs::read(storage.media_root.join(&key)).await {
        Ok(body) => Download::File {
            body,
            disposition: content_disposition(&format!("{slug}.gpx")),
        },
        Err(_) => Download::Unavailable,
    })
}

/// `PurePosixPath` neither absolute nor with a `..` part.
fn safe_key(key: &str) -> bool {
    !key.starts_with('/') && !key.split('/').any(|part| part == "..")
}

/// `os.path.lexists`, which `FileSystemStorage.exists` uses.
async fn exists(path: &Path) -> bool {
    tokio::fs::symlink_metadata(path).await.is_ok()
}

/// `urllib.parse.quote(key, safe="/")` over the UTF-8 bytes.
fn quote(text: &str) -> String {
    let mut quoted = String::with_capacity(text.len());
    for byte in text.bytes() {
        if byte.is_ascii_alphanumeric() || b"_.-~/".contains(&byte) {
            quoted.push(char::from(byte));
        } else {
            quoted.push_str(&format!("%{byte:02X}"));
        }
    }
    quoted
}

/// `django.utils.http.content_disposition_header(True, filename)`.
fn content_disposition(filename: &str) -> String {
    if filename.is_ascii() {
        let escaped = filename.replace('\\', "\\\\").replace('"', "\\\"");
        format!("attachment; filename=\"{escaped}\"")
    } else {
        format!("attachment; filename*=utf-8''{}", quote(filename))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keys_follow_the_django_checks() {
        assert!(safe_key("gpx/route.gpx"));
        assert!(safe_key("gpx/./route..gpx"));
        assert!(!safe_key("/etc/passwd"));
        assert!(!safe_key("gpx/../../etc/passwd"));
        assert!(!safe_key(".."));
    }

    #[test]
    fn quoting_matches_python() {
        assert_eq!(quote("gpx/a b+č.gpx"), "gpx/a%20b%2B%C4%8D.gpx");
        assert_eq!(
            content_disposition("okruh.gpx"),
            "attachment; filename=\"okruh.gpx\""
        );
        assert_eq!(
            content_disposition("a\"b.gpx"),
            "attachment; filename=\"a\\\"b.gpx\""
        );
        assert_eq!(
            content_disposition("přehrada.gpx"),
            "attachment; filename*=utf-8''p%C5%99ehrada.gpx"
        );
    }
}
