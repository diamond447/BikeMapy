//! Query parameters read the way Django and DRF read them.

/// Why a request gets no data answer.
#[derive(Debug, PartialEq)]
pub enum Rejection {
    /// 400 with DRF's `{"detail": ...}` body.
    BadRequest(String),
    /// 404 with DRF's `{"detail": ...}` body.
    NotFound(&'static str),
    /// 501: valid, but only the Django backend answers it so far.
    NotImplemented(&'static str),
}

/// Django's `QueryDict.get`: the last value of a repeated parameter.
pub fn param<'a>(query: &'a [(String, String)], name: &str) -> Option<&'a str> {
    query
        .iter()
        .rev()
        .find(|(key, _)| key == name)
        .map(|(_, value)| value.as_str())
}

/// `_decimal` in views_routes.py: Python's `Decimal`, then `float`.
pub fn decimal(raw: &str, name: &str) -> Result<f64, Rejection> {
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
pub fn integer(raw: &str, name: &str) -> Result<i64, Rejection> {
    raw.trim()
        .parse()
        .map_err(|_| Rejection::BadRequest(format!("{name} must be an integer")))
}

/// `params.get(name, "").strip()`, `None` when blank.
pub fn stripped(query: &[(String, String)], name: &str) -> Option<String> {
    param(query, name)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
}

/// Django re-raises a `ValidationError` as `ParseError(str(exc))`, which renders
/// the message inside a Python list.
pub fn validation(message: &str) -> Rejection {
    Rejection::BadRequest(format!("['{message}']"))
}

/// `near_point`: `longitude,latitude` inside the world.
pub fn near_point(query: &[(String, String)]) -> Result<Option<(f64, f64)>, Rejection> {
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

/// A request that failed after its parameters parsed.
pub enum Failure {
    Rejected(Rejection),
    Database(sqlx::Error),
}

impl From<sqlx::Error> for Failure {
    fn from(error: sqlx::Error) -> Self {
        Self::Database(error)
    }
}
