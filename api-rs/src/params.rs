//! Query parameters read the way Django and DRF read them.

/// Why a request gets no data answer.
#[derive(Clone, Debug, PartialEq)]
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

/// Python's `str.strip()`: Unicode whitespace and the separators `\x1c`-`\x1f`,
/// which `char::is_whitespace` leaves.
pub fn python_strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
}

/// A number written in a form only Python reads (non-ASCII digits, or
/// underscores in a decimal): Django answers it, through nginx's 501 fallback.
fn python_only() -> Rejection {
    Rejection::NotImplemented("numbers written this way")
}

/// One leading sign, as Python allows it.
fn unsigned(text: &str) -> (bool, &str) {
    match text.as_bytes().first() {
        Some(b'-') => (true, &text[1..]),
        Some(b'+') => (false, &text[1..]),
        _ => (false, text),
    }
}

/// Python's `int(text)`: `None` where it raises `ValueError`. Values beyond
/// `i64` saturate; every caller only compares or caps them, as Django does.
pub fn python_int(text: &str) -> Result<Option<i64>, Rejection> {
    let text = python_strip(text);
    if !text.is_ascii() {
        return Err(python_only());
    }
    let (negative, digits) = unsigned(text);
    // Single underscores between digits, as in `1_000`.
    if digits.is_empty()
        || digits
            .split('_')
            .any(|group| group.is_empty() || !group.bytes().all(|b| b.is_ascii_digit()))
    {
        return Ok(None);
    }
    let digits: String = digits.chars().filter(|c| *c != '_').collect();
    // Only an overflow fails now.
    let value = digits.parse::<i64>().unwrap_or(i64::MAX);
    Ok(Some(if negative { -value } else { value }))
}

/// `_decimal` in views_routes.py: Python's `Decimal`, then `float`.
pub fn decimal(raw: &str, name: &str) -> Result<f64, Rejection> {
    let value = python_strip(raw);
    if !value.is_ascii() || value.contains('_') {
        return Err(python_only());
    }
    let (_, digits) = unsigned(value);
    let word = digits.to_ascii_lowercase();
    let not_a_number = ["nan", "snan"].iter().any(|prefix| {
        word.strip_prefix(prefix)
            .is_some_and(|payload| payload.bytes().all(|b| b.is_ascii_digit()))
    });
    if not_a_number || matches!(word.as_str(), "inf" | "infinity") {
        return Err(Rejection::BadRequest(format!(
            "{name} must be a finite decimal number"
        )));
    }
    // One sign at most, before the digits; signs further on are the exponent's.
    let plain = digits.starts_with(|c: char| c.is_ascii_digit() || c == '.')
        && digits
            .chars()
            .all(|c| c.is_ascii_digit() || matches!(c, '.' | 'e' | 'E' | '+' | '-'));
    // PostgreSQL's numeric overflows long before `Decimal` does (`1e-17000`),
    // and Django then fails; leave such numbers to it.
    let exponent = digits.split_once(['e', 'E']).map_or(0, |(_, exponent)| {
        python_int(exponent).ok().flatten().unwrap_or(0)
    });
    if plain && (digits.len() > 100 || exponent.unsigned_abs() > 1000) {
        return Err(python_only());
    }
    match digits.parse::<f64>() {
        // A finite `Decimal` beyond `f64` (`1e999`): Django decides.
        Ok(number) if plain && !number.is_finite() => Err(python_only()),
        Ok(number) if plain => Ok(if value.starts_with('-') {
            -number
        } else {
            number
        }),
        _ => Err(Rejection::BadRequest(format!(
            "{name} must be a decimal number"
        ))),
    }
}

/// `_int` in views_routes.py: Python's `int(str)`.
pub fn integer(raw: &str, name: &str) -> Result<i64, Rejection> {
    python_int(raw)?.ok_or_else(|| Rejection::BadRequest(format!("{name} must be an integer")))
}

/// Python's `float(text)`, `None` where it raises `ValueError`.
fn python_float(text: &str) -> Result<Option<f64>, Rejection> {
    let text = python_strip(text);
    if !text.is_ascii() || text.contains('_') {
        return Err(python_only());
    }
    // Rust also reads `inf`, `infinity` and `nan` in any case, with a sign.
    Ok(text.parse().ok())
}

/// `params.get(name, "").strip()`, `None` when blank.
pub fn stripped(query: &[(String, String)], name: &str) -> Option<String> {
    param(query, name)
        .map(python_strip)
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
    let raw = python_strip(param(query, "near").unwrap_or_default());
    if raw.is_empty() {
        return Ok(None);
    }
    let parts: Vec<&str> = raw.split(',').collect();
    let malformed = || Rejection::BadRequest("near must be 'longitude,latitude'".into());
    // Python reads both parts before it unpacks them.
    let mut numbers = Vec::with_capacity(parts.len());
    for part in &parts {
        numbers.push(python_float(part)?);
    }
    let [Some(longitude), Some(latitude)] = numbers.as_slice() else {
        return Err(malformed());
    };
    let (longitude, latitude) = (*longitude, *latitude);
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

#[cfg(test)]
mod tests {
    use super::*;

    fn not_implemented<T: std::fmt::Debug>(result: Result<T, Rejection>) -> bool {
        matches!(result, Err(Rejection::NotImplemented(_)))
    }

    #[test]
    fn integers_read_as_python_int() {
        assert_eq!(python_int(" 42\n").unwrap(), Some(42));
        assert_eq!(python_int("\x1c+7\x1f").unwrap(), Some(7));
        assert_eq!(python_int("1_000").unwrap(), Some(1000));
        assert_eq!(python_int("-5").unwrap(), Some(-5));
        assert_eq!(python_int("99999999999999999999").unwrap(), Some(i64::MAX));
        assert_eq!(
            python_int("-99999999999999999999").unwrap(),
            Some(-i64::MAX)
        );
        for invalid in ["", " ", "1.0", "1__0", "_1", "1_", "+-1", "0x10", "1e3"] {
            assert_eq!(python_int(invalid).unwrap(), None, "{invalid:?}");
        }
        // Non-ASCII digits (and fullwidth signs) are Django's to read.
        assert!(not_implemented(python_int("２０２６")));
        assert!(not_implemented(python_int("١")));
    }

    #[test]
    fn decimals_read_as_python_decimal() {
        assert_eq!(decimal(" 1.5e3 ", "x").unwrap(), 1500.0);
        assert_eq!(decimal("-.5", "x").unwrap(), -0.5);
        assert_eq!(decimal("1e-400", "x").unwrap(), 0.0);
        let finite = Rejection::BadRequest("x must be a finite decimal number".into());
        for word in ["inf", "-Infinity", "NaN", "nan123", "sNaN", "+snan7"] {
            assert_eq!(decimal(word, "x"), Err(finite.clone()), "{word}");
        }
        let invalid = Rejection::BadRequest("x must be a decimal number".into());
        for text in ["", "abc", "--1", "nan1a", "1,5", "0x1"] {
            assert_eq!(decimal(text, "x"), Err(invalid.clone()), "{text:?}");
        }
        assert!(not_implemented(decimal("1_000", "x")));
        assert!(not_implemented(decimal("1e-17000", "x")));
        assert!(not_implemented(decimal(
            &format!("0.{}1", "0".repeat(200)),
            "x"
        )));
        assert!(not_implemented(decimal("1e999", "x")));
        assert!(not_implemented(decimal("٣", "x")));
    }

    #[test]
    fn strip_matches_python() {
        assert_eq!(python_strip("\x1c\u{3000} brno \x1f\u{a0}"), "brno");
        let query = [("search".to_owned(), "\x1f".to_owned())];
        assert_eq!(stripped(&query, "search"), None);
    }

    #[test]
    fn near_reads_floats_as_python() {
        let near = |raw: &str| near_point(&[("near".to_owned(), raw.to_owned())]);
        assert_eq!(near(" 16.6 , 49.2 ").unwrap(), Some((16.6, 49.2)));
        assert_eq!(
            near("inf,1"),
            Err(Rejection::BadRequest("near is outside the world".into()))
        );
        assert!(not_implemented(near("1_6,49")));
        assert_eq!(
            near("16.6"),
            Err(Rejection::BadRequest(
                "near must be 'longitude,latitude'".into()
            ))
        );
    }
}
