"""scripts/compare_read_apis.py, which compares Django and api-rs on the server."""

import hashlib
import threading
from collections.abc import Iterator
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from scripts.compare_read_apis import differences, main, read_env_file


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


class _EchoingApi(BaseHTTPRequestHandler):
    """Answers with its own URL, as a list does in its links, and honours its ETag."""

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        body = f'{{"results":[],"next":"{self.path}"}}'.encode()
        etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
        status = 304 if self.headers.get("If-None-Match") == etag else 200
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", "0" if status == 304 else str(len(body)))
        self.end_headers()
        if status == 200:
            self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def echoing_apis() -> Iterator[tuple[str, str]]:
    servers = [ThreadingHTTPServer(("127.0.0.1", 0), _EchoingApi) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield tuple(f"http://127.0.0.1:{server.server_address[1]}" for server in servers)  # type: ignore[misc]
    for server in servers:
        server.shutdown()


def test_the_conditional_request_repeats_the_url_its_etag_came_from(
    echoing_apis: tuple[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    django, rust = echoing_apis
    status = main(["--django", django, "--rust", rust, "--repeat", "1", "--pause", "0"])
    assert "list, If-None-Match: same" in capsys.readouterr().out
    assert status == 0
