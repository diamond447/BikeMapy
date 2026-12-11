//! DRF's `PageNumberPagination` as `RoutePagination` configures it, with the
//! absolute `next`/`previous` links DRF builds from the request.

use axum::http::{HeaderMap, header};

use crate::params::{Rejection, param, python_int};

const PAGE_SIZE: usize = 20;
const MAX_PAGE_SIZE: usize = 100;

/// One page of `count` items: `items` is the slice to render.
#[derive(Debug, PartialEq)]
pub struct Page {
    pub number: usize,
    pub num_pages: usize,
    pub items: std::ops::Range<usize>,
}

/// `get_page_size`: a positive `page_size`, capped; anything else is the default.
fn page_size(query: &[(String, String)]) -> Result<usize, Rejection> {
    let size = match param(query, "page_size") {
        Some(raw) => python_int(raw)?,
        None => None,
    };
    Ok(size.filter(|size| *size > 0).map_or(PAGE_SIZE, |size| {
        usize::try_from(size).map_or(MAX_PAGE_SIZE, |size| size.min(MAX_PAGE_SIZE))
    }))
}

/// `paginate_queryset`: `page` (or `last`) over Django's `Paginator`.
pub fn paginate(query: &[(String, String)], count: usize) -> Result<Page, Rejection> {
    let size = page_size(query)?;
    // allow_empty_first_page: an empty list still has page 1.
    let num_pages = count.max(1).div_ceil(size);
    let raw = param(query, "page").filter(|raw| !raw.is_empty());
    let number = match raw {
        None => 1,
        Some("last") => num_pages as i64,
        Some(raw) => python_int(raw)?.ok_or(Rejection::NotFound("Invalid page."))?,
    };
    let number = usize::try_from(number)
        .ok()
        .filter(|number| (1..=num_pages).contains(number))
        .ok_or(Rejection::NotFound("Invalid page."))?;
    let start = (number - 1) * size;
    Ok(Page {
        number,
        num_pages,
        items: start..(start + size).min(count),
    })
}

/// `request.build_absolute_uri()` without its query: Django's scheme from
/// `SECURE_PROXY_SSL_HEADER` and host from `Host` (or `X-Forwarded-Host` with
/// `USE_X_FORWARDED_HOST`).
pub fn absolute_base(headers: &HeaderMap, path: &str, forwarded_host: bool) -> String {
    let text = |name: &str| headers.get(name).and_then(|value| value.to_str().ok());
    let scheme = match text("x-forwarded-proto") {
        Some(proto) if proto.split(',').next().unwrap_or_default().trim() == "https" => "https",
        _ => "http",
    };
    let host = forwarded_host
        .then(|| text("x-forwarded-host"))
        .flatten()
        .or_else(|| text(header::HOST.as_str()))
        .unwrap_or("localhost");
    format!("{scheme}://{host}{path}")
}

/// Python's `quote_plus`: spaces become `+`, all but `A-Za-z0-9_.-~` escaped.
fn quote_plus(text: &str) -> String {
    let mut quoted = String::with_capacity(text.len());
    for byte in text.bytes() {
        match byte {
            b' ' => quoted.push('+'),
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'_' | b'.' | b'-' | b'~' => {
                quoted.push(byte as char);
            }
            _ => quoted.push_str(&format!("%{byte:02X}")),
        }
    }
    quoted
}

/// DRF's `replace_query_param` (`Some`) or `remove_query_param` (`None`):
/// `parse_qs`, set or drop the key, then `urlencode(sorted(...), doseq=True)`.
fn with_page(base: &str, raw_query: &str, page: Option<usize>) -> String {
    let mut fields: Vec<(String, Vec<String>)> = Vec::new();
    for (key, value) in form_urlencoded::parse(raw_query.as_bytes()).into_owned() {
        match fields.iter_mut().find(|(name, _)| *name == key) {
            Some((_, values)) => values.push(value),
            None => fields.push((key, vec![value])),
        }
    }
    fields.retain(|(name, _)| name != "page");
    if let Some(page) = page {
        fields.push(("page".into(), vec![page.to_string()]));
    }
    fields.sort_by(|a, b| a.0.cmp(&b.0));
    let query: Vec<String> = fields
        .iter()
        .flat_map(|(name, values)| {
            values
                .iter()
                .map(move |value| format!("{}={}", quote_plus(name), quote_plus(value)))
        })
        .collect();
    if query.is_empty() {
        base.to_owned()
    } else {
        format!("{base}?{}", query.join("&"))
    }
}

/// `get_next_link` and `get_previous_link`.
pub fn links(base: &str, raw_query: &str, page: &Page) -> (Option<String>, Option<String>) {
    let next =
        (page.number < page.num_pages).then(|| with_page(base, raw_query, Some(page.number + 1)));
    let previous = (page.number > 1).then(|| {
        let previous = page.number - 1;
        with_page(base, raw_query, (previous > 1).then_some(previous))
    });
    (next, previous)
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
    fn pages_follow_drf_and_the_django_paginator() {
        assert_eq!(
            paginate(&query(""), 0),
            Ok(Page {
                number: 1,
                num_pages: 1,
                items: 0..0
            })
        );
        assert_eq!(paginate(&query("page=3"), 45).unwrap().items, 40..45);
        assert_eq!(
            paginate(&query("page=last&page_size=10"), 45)
                .unwrap()
                .number,
            5
        );
        assert_eq!(
            paginate(&query("page=&page_size=0"), 45).unwrap().items,
            0..20
        );
        assert_eq!(
            paginate(&query("page_size=500"), 450).unwrap().items,
            0..100
        );
        assert_eq!(paginate(&query("page_size=x"), 45).unwrap().num_pages, 3);
        for bad in ["page=4", "page=0", "page=1.0", "page=two"] {
            assert_eq!(
                paginate(&query(bad), 45),
                Err(Rejection::NotFound("Invalid page.")),
                "{bad}"
            );
        }
    }

    #[test]
    fn links_are_rebuilt_like_drf() {
        let base = "https://api.example/api/v1/routes/threads/";
        let page = Page {
            number: 2,
            num_pages: 3,
            items: 20..40,
        };
        let (next, previous) = links(base, "search=okruh+kolem%C5%99&page=2&b=1&a=~*&b=2", &page);
        assert_eq!(
            next.unwrap(),
            format!("{base}?a=~%2A&b=1&b=2&page=3&search=okruh+kolem%C5%99")
        );
        assert_eq!(
            previous.unwrap(),
            format!("{base}?a=~%2A&b=1&b=2&search=okruh+kolem%C5%99")
        );
        let first = Page {
            number: 2,
            num_pages: 2,
            items: 20..21,
        };
        assert_eq!(links(base, "page=2", &first), (None, Some(base.to_owned())));
    }

    #[test]
    fn the_base_follows_the_proxy_headers() {
        let mut headers = HeaderMap::new();
        headers.insert("host", "bikemapy.example".parse().unwrap());
        headers.insert("x-forwarded-proto", "https, http".parse().unwrap());
        headers.insert("x-forwarded-host", "other.example".parse().unwrap());
        assert_eq!(
            absolute_base(&headers, "/p/", false),
            "https://bikemapy.example/p/"
        );
        assert_eq!(
            absolute_base(&headers, "/p/", true),
            "https://other.example/p/"
        );
    }
}
