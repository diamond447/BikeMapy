"""scripts/compare_read_apis.py, which compares Django and api-rs on the server."""

from email.message import Message
from pathlib import Path

from scripts.compare_read_apis import differences, read_env_file


def _answer(status: int, body: bytes, **headers: str) -> tuple[int, bytes, Message, float]:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return status, body, message, 1.0


def test_answers_must_match_byte_for_byte_with_their_headers() -> None:
    django = _answer(200, b'{"a":1.0}', Content_Type="application/json", ETag='"x"')
    assert differences("/api/v1/routes/", django, django) == []
    # Equal JSON, other bytes (and so another ETag).
    rust = _answer(200, b'{"a":1}', Content_Type="application/json", ETag='"y"')
    found = differences("/api/v1/routes/", django, rust)
    assert any(item.startswith("ETag") for item in found)
    assert any(item.startswith("bytes at 6") for item in found)
    assert differences("/api/v1/", _answer(404, b""), _answer(200, b"")) == ["status 404 vs 200"]


def test_gpx_downloads_must_hand_nginx_the_stored_file(tmp_path: Path) -> None:
    gpx = "/api/v1/routes/x/gpx/"
    headers = {"Content_Type": "application/gpx+xml", "Content_Disposition": "attachment"}
    django = _answer(200, b"<gpx/>", **headers)
    stored = tmp_path / "gpx" / "a b.gpx"
    stored.parent.mkdir()
    stored.write_bytes(b"<gpx/>")
    rust = _answer(200, b"", X_Accel_Redirect="/_protected_gpx/gpx/a%20b.gpx", **headers)
    assert differences(gpx, django, rust, tmp_path) == []
    stored.write_bytes(b"<other/>")
    assert differences(gpx, django, rust, tmp_path) != []
    elsewhere = _answer(200, b"", X_Accel_Redirect="/media/gpx/a.gpx", **headers)
    assert differences(gpx, django, elsewhere) != []


def test_the_env_file_is_read_as_compose_reads_it(tmp_path: Path) -> None:
    env = tmp_path / ".env.production"
    env.write_text(
        "# comment\nPUBLIC_HOST=api.example\nPROXY_BIND=10.0.0.7\n"
        "READ_ONLY_PREVIEW_ORIGIN_REGEX=\\Ahttps://([a-z]+\\.)+x\\Z\n"
    )
    settings = read_env_file(env)
    assert settings["PUBLIC_HOST"] == "api.example"
    assert settings["PROXY_BIND"] == "10.0.0.7"
    assert settings["READ_ONLY_PREVIEW_ORIGIN_REGEX"] == "\\Ahttps://([a-z]+\\.)+x\\Z"
