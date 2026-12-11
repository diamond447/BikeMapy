//! Django's `ALLOWED_HOSTS` check, as `HttpRequest.get_host` makes it.

use std::sync::LazyLock;

use axum::http::HeaderMap;
use regex::Regex;

/// `django.http.request.host_validation_re`.
static HOST: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^([a-z0-9.-]+|\[[a-f0-9]*:[a-f0-9.:]+\])(?::([0-9]+))?$").expect("a valid pattern")
});

/// `_get_raw_host`: `X-Forwarded-Host` with `USE_X_FORWARDED_HOST`, else `Host`.
pub fn raw_host(headers: &HeaderMap, forwarded_host: bool) -> Option<&str> {
    let forwarded = forwarded_host
        .then(|| headers.get("x-forwarded-host"))
        .flatten();
    forwarded
        .or_else(|| headers.get("host"))
        .and_then(|value| value.to_str().ok())
}

/// `split_domain_port`: the lowercased domain, without a trailing dot.
fn domain(host: &str) -> Option<String> {
    let host = host.to_lowercase();
    let captures = HOST.captures(&host)?;
    let domain = captures.get(1)?.as_str();
    let domain = domain.strip_suffix('.').unwrap_or(domain);
    (!domain.is_empty()).then(|| domain.to_owned())
}

/// `is_same_domain`.
fn same_domain(host: &str, pattern: &str) -> bool {
    let pattern = pattern.to_lowercase();
    match pattern.strip_prefix('.') {
        Some(bare) => host.ends_with(&pattern) || host == bare,
        None => host == pattern,
    }
}

/// Whether Django's `get_host` returns `host` instead of raising `DisallowedHost`.
pub fn allowed(host: Option<&str>, allowed_hosts: &[String], debug: bool) -> bool {
    let Some(domain) = host.and_then(domain) else {
        return false;
    };
    let debug_defaults = [".localhost", "127.0.0.1", "[::1]"].map(str::to_owned);
    let patterns = if debug && allowed_hosts.is_empty() {
        &debug_defaults[..]
    } else {
        allowed_hosts
    };
    patterns
        .iter()
        .any(|pattern| pattern == "*" || (!pattern.is_empty() && same_domain(&domain, pattern)))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hosts(list: &[&str]) -> Vec<String> {
        list.iter().map(|host| (*host).to_owned()).collect()
    }

    #[test]
    fn hosts_follow_django() {
        let list = hosts(&["api.bikemapy.cz", ".example.org", "127.0.0.1"]);
        for host in [
            "api.bikemapy.cz",
            "API.BikeMapy.cz:443",
            "api.bikemapy.cz.",
            "example.org",
            "a.b.example.org",
            "127.0.0.1:8080",
        ] {
            assert!(allowed(Some(host), &list, false), "{host}");
        }
        for host in [
            "evil.example",
            "api.bikemapy.cz.evil.example",
            "notexample.org",
            "api.bikemapy.cz/phish?",
            "a, api.bikemapy.cz",
            "",
        ] {
            assert!(!allowed(Some(host), &list, false), "{host}");
        }
        assert!(!allowed(None, &list, false));
        assert!(allowed(Some("anything.example"), &hosts(&["*"]), false));
        assert!(allowed(Some("app.localhost"), &[], true));
        assert!(allowed(Some("[::1]:8000"), &[], true));
        assert!(!allowed(Some("app.localhost"), &[], false));
    }
}
