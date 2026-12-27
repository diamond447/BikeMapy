"""The production Nginx config routes api-rs reads and falls back to Django.

Runs the real deploy/nginx.conf and deploy/nginx-api-rs.conf with the upstream
names pointed at stub servers. Needs the nginx binary; CI installs it in the
"Rust read API" job.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

NGINX = shutil.which("nginx") or ("/usr/sbin/nginx" if Path("/usr/sbin/nginx").exists() else None)
DEPLOY = Path(__file__).parents[3] / "deploy"
VIEWPORT = "/api/v1/routes/viewport/?west=14&south=49&east=15&north=50&zoom=10"
ROUTE_ID = "0b9f3a52-6c1e-4c3e-9a8e-2f1d4c5b6a7e"
GPX_KEY = "gpx/0b/route.gpx"
SNAPSHOT_VERSION = "0123456789abcdef"
SNAPSHOT_TILES = bytes(range(256)) * 8

pytestmark = [
    pytest.mark.nginx,
    pytest.mark.skipif(NGINX is None, reason="requires the nginx binary"),
]


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _stub(name: str) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            path = urlsplit(self.path).path
            query = parse_qs(urlsplit(self.path).query)
            if name == "api-rs" and path.endswith("/gpx/"):
                # What api-rs answers with GPX_INTERNAL_REDIRECT=true.
                self.send_response(200)
                self.send_header("Content-Type", "application/gpx+xml")
                self.send_header("Content-Disposition", 'attachment; filename="route.gpx"')
                self.send_header("X-Accel-Redirect", f"/_protected_gpx/{GPX_KEY}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 200
            if name == "api-rs" and any(query.get("search", [""])[0].strip() for _ in [0]):
                status = 501
            if name == "api-rs" and query.get("zoom") == ["bad"]:
                status = 400
            if name == "api-rs" and "fail" in query:
                status = int(query["fail"][0])
            self._answer(status)

        def do_HEAD(self) -> None:  # noqa: N802 - http.server API
            self.send_response(200)
            self.send_header("X-Stub", name)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            self._answer(405 if name == "api-rs" else 201)

        def _answer(self, status: int) -> None:
            body = json.dumps(
                {"from": name, "path": urlsplit(self.path).path, "method": self.command}
            ).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _nginx_args(tmp_path: Path, *extra: str) -> list[str]:
    assert NGINX is not None
    directives = f"pid {tmp_path / 'nginx.pid'};"
    if os.geteuid() == 0:
        # Workers would run as nobody and could not read the private pytest tmp dir.
        directives += " user root;"
    return [
        NGINX,
        "-p",
        str(tmp_path),
        "-c",
        str(tmp_path / "nginx.conf"),
        "-g",
        directives,
        *extra,
    ]


def _start_nginx(tmp_path: Path, *, api_rs_port: int, django_port: int, routes: bool) -> int:
    port = _free_port()
    snippets = tmp_path / "bikemapy.d"
    snippets.mkdir()
    if routes:
        snippet = (DEPLOY / "nginx-api-rs.conf").read_text()
        snippet = snippet.replace("http://api-rs:8001", f"http://127.0.0.1:{api_rs_port}")
        snippet = snippet.replace("http://backend:8000", f"http://127.0.0.1:{django_port}")
        snippet = snippet.replace("/etc/nginx/proxy_params", str(DEPLOY / "proxy_params"))
        (snippets / "api-rs.conf").write_text(snippet)
    media = tmp_path / "media"
    (media / GPX_KEY).parent.mkdir(parents=True)
    (media / GPX_KEY).write_bytes(b"<gpx>payload</gpx>")
    snapshot = tmp_path / "snapshot"
    (snapshot / "v" / SNAPSHOT_VERSION).mkdir(parents=True)
    (snapshot / "current.json").write_text(json.dumps({"version": SNAPSHOT_VERSION}))
    (snapshot / "v" / SNAPSHOT_VERSION / "routes.pmtiles").write_bytes(SNAPSHOT_TILES)
    (snapshot / "v" / SNAPSHOT_VERSION / "ids.json").write_text("[]")
    (snapshot / ".lock").write_text("")
    config = (DEPLOY / "nginx.conf").read_text()
    assert "include /etc/nginx/bikemapy.d/*.conf;" in config
    assert "alias /app/storage/media/;" in config
    assert config.count("/app/snapshot/") == 2
    config = (
        config.replace("/etc/nginx/bikemapy.d", str(snippets))
        .replace("alias /app/storage/media/;", f"alias {media}/;")
        .replace("/app/snapshot/", f"{snapshot}/")
        .replace("/etc/nginx/proxy_params", str(DEPLOY / "proxy_params"))
        .replace("http://backend:8000", f"http://127.0.0.1:{django_port}")
        .replace("listen 80;", f"listen 127.0.0.1:{port};")
        .replace("access_log /dev/stdout json;", f"access_log {tmp_path / 'access.log'} json;")
        .replace("error_log /dev/stderr warn;", f"error_log {tmp_path / 'error.log'} warn;")
    )
    (tmp_path / "nginx.conf").write_text(config)
    (tmp_path / "logs").mkdir()
    # The master daemonises; a captured pipe would stay open until it exits.
    log = tmp_path / "start.log"
    with log.open("w") as output:
        subprocess.run(_nginx_args(tmp_path), check=True, stdout=output, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return port
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("nginx did not listen")


def _raw(
    port: int, path: str, data: bytes | None = None, headers: dict[str, str] | None = None
) -> tuple[int, bytes, Message]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def _send(port: int, request_line: bytes) -> tuple[int, bytes]:
    """A request urllib would refuse or re-encode, sent as written."""

    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.sendall(request_line + b"\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        answer = b""
        while chunk := connection.recv(65536):
            answer += chunk
    head, _, body = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), body


def _get(port: int, path: str, data: bytes | None = None) -> tuple[int, dict[str, object], Message]:
    status, body, headers = _raw(port, path, data)
    return status, json.loads(body), headers


@pytest.fixture
def stubs() -> Iterator[tuple[int, int]]:
    api_rs, django = _stub("api-rs"), _stub("django")
    yield api_rs.server_address[1], django.server_address[1]
    api_rs.shutdown()
    django.shutdown()


@pytest.fixture
def start_nginx(tmp_path: Path) -> Iterator[Callable[..., int]]:
    started: list[Path] = []

    def start(*, api_rs_port: int, django_port: int, routes: bool = True) -> int:
        directory = tmp_path / f"nginx-{len(started)}"
        directory.mkdir()
        started.append(directory)
        return _start_nginx(
            directory, api_rs_port=api_rs_port, django_port=django_port, routes=routes
        )

    yield start
    for directory in started:
        subprocess.run(_nginx_args(directory, "-s", "stop"), check=False)


@pytest.fixture
def nginx(start_nginx: Callable[..., int], stubs: tuple[int, int]) -> int:
    return start_nginx(api_rs_port=stubs[0], django_port=stubs[1])


def test_viewport_goes_to_api_rs(nginx: int) -> None:
    status, body, headers = _get(nginx, VIEWPORT)
    assert (status, body["from"]) == (200, "api-rs")
    assert headers["X-BikeMapy-Upstream"] == "api-rs"


def test_what_api_rs_does_not_serve_falls_back_to_django(nginx: int) -> None:
    status, body, headers = _get(nginx, VIEWPORT + "&search=brno")
    assert (status, body["from"], body["path"]) == (200, "django", "/api/v1/routes/viewport/")
    assert headers["X-BikeMapy-Upstream"] == "django"


def test_what_api_rs_could_not_answer_falls_back_to_django(nginx: int) -> None:
    # 503: a database error or timeout in api-rs.
    status, body, headers = _get(nginx, "/api/v1/routes/?fail=503")
    assert (status, body["from"]) == (200, "django")
    assert headers["X-BikeMapy-Upstream"] == "django"
    # A 500 is not hidden: api-rs answers 503 for everything it hands over.
    status, body, _ = _get(nginx, "/api/v1/routes/?fail=500")
    assert (status, body["from"]) == (500, "api-rs")


@pytest.mark.parametrize("query", [b'q="x"', b"q=<x>", b"q=\xc5\x99", b"q=\xff"])
def test_queries_the_api_rs_parser_refuses_go_to_django(nginx: int, query: bytes) -> None:
    status, body = _send(nginx, b"GET /api/v1/routes/?" + query + b" HTTP/1.1")
    assert (status, json.loads(body)["from"]) == (200, "django")


def test_json_is_compressed_and_map_tiles_are_not(nginx: int) -> None:
    gzipped = {"Accept-Encoding": "gzip"}
    path = f"/api/v1/routes/by-slug/{'a' * 2000}/"
    status, body, headers = _raw(nginx, path, headers=gzipped)
    assert (status, headers["Content-Encoding"]) == (200, "gzip")
    assert json.loads(gzip.decompress(body))["path"] == path
    status, body, headers = _raw(
        nginx, f"/snapshot/v/{SNAPSHOT_VERSION}/routes.pmtiles", headers=gzipped
    )
    assert (status, body, headers["Content-Encoding"]) == (200, SNAPSHOT_TILES, None)


def test_head_requests_go_to_api_rs(nginx: int) -> None:
    request = urllib.request.Request(f"http://127.0.0.1:{nginx}/api/v1/routes/", method="HEAD")
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.headers["X-Stub"] == "api-rs"


def test_the_access_log_shows_fallbacks_without_addresses(nginx: int, tmp_path: Path) -> None:
    _get(nginx, "/api/v1/routes/")
    _get(nginx, "/api/v1/routes/?fail=503")
    _get(nginx, "/api/schema/")
    deadline = time.monotonic() + 5
    log = next(tmp_path.glob("nginx-*/access.log"))
    while len(lines := log.read_text().splitlines()) < 3 and time.monotonic() < deadline:
        time.sleep(0.05)
    served, fallback, django = (json.loads(line) for line in lines[:3])
    assert (served["upstream"], served["upstream_status"]) == ("api-rs", "200")
    # What docs/deployment.md counts: only a fallback names django.
    assert (fallback["upstream"], fallback["upstream_status"]) == ("django", "503 : 200")
    assert (django["upstream"], django["upstream_status"]) == ("", "200")
    assert all(entry["remote"] == "-" for entry in (served, fallback, django))
    assert "127.0.0.1" not in log.read_text()


def test_client_errors_from_api_rs_pass_through(nginx: int) -> None:
    status, body, _ = _get(nginx, "/api/v1/routes/viewport/?zoom=bad")
    assert (status, body["from"]) == (400, "api-rs")


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/",
        "/api/v1/routes/",
        "/api/v1/routes/?page=2&near=16.6,49.2",
        "/api/v1/routes/threads/?near=16.6,49.2",
        f"/api/v1/routes/{ROUTE_ID}/",
        f"/api/v1/routes/{ROUTE_ID}/?include=geometry",
        f"/api/v1/routes/{ROUTE_ID}/geometry/",
        "/api/v1/routes/by-slug/okruh-kolem-prehrady/",
    ],
)
def test_the_public_reads_go_to_api_rs(nginx: int, path: str) -> None:
    status, body, headers = _get(nginx, path)
    assert (status, body["from"], body["path"]) == (200, "api-rs", urlsplit(path).path)
    assert headers["X-BikeMapy-Upstream"] == "api-rs"


@pytest.mark.parametrize(
    "path",
    [
        f"/api/v1/routes/{ROUTE_ID}/reports/",
        "/api/v1/analytics/events/",
        "/api/v1/routes/a/b/",
        f"/api/v1/routes/{ROUTE_ID}/gpx/extra/",
        "/api/v1",
        "/api/v2/routes/",
        "/api/schema/",
        "/api/docs/",
    ],
)
def test_other_api_paths_stay_on_django(nginx: int, path: str) -> None:
    status, body, headers = _get(nginx, path)
    assert (status, body["from"]) == (200, "django")
    assert "X-BikeMapy-Upstream" not in headers


def test_writes_reach_django(nginx: int) -> None:
    report = f"/api/v1/routes/{ROUTE_ID}/reports/"
    status, body, _ = _get(nginx, report, data=b'{"reason": "broken"}')
    assert (status, body["from"], body["method"]) == (201, "django", "POST")
    # A method api-rs does not answer (405) is Django's to answer.
    status, body, headers = _get(nginx, "/api/v1/routes/", data=b"{}")
    assert (status, body["from"], body["method"]) == (201, "django", "POST")
    assert headers["X-BikeMapy-Upstream"] == "django"


def test_gpx_downloads_are_handed_to_the_internal_location(nginx: int) -> None:
    status, body, headers = _raw(nginx, f"/api/v1/routes/{ROUTE_ID}/gpx/")
    assert (status, body) == (200, b"<gpx>payload</gpx>")
    assert headers["Content-Disposition"] == 'attachment; filename="route.gpx"'
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "X-Accel-Redirect" not in headers
    # The web fetches the file from its own origin.
    assert headers["Access-Control-Allow-Origin"] == "*"
    # The internal location itself is not reachable from outside.
    assert _raw(nginx, f"/_protected_gpx/{GPX_KEY}")[0] == 404


def test_a_stopped_api_rs_falls_back_to_django(
    start_nginx: Callable[..., int], stubs: tuple[int, int]
) -> None:
    port = start_nginx(api_rs_port=_free_port(), django_port=stubs[1])
    status, body, headers = _get(port, VIEWPORT)
    assert (status, body["from"]) == (200, "django")
    assert headers["X-BikeMapy-Upstream"] == "django"


def test_without_the_routes_file_nginx_serves_everything_from_django(
    start_nginx: Callable[..., int], stubs: tuple[int, int]
) -> None:
    port = start_nginx(api_rs_port=stubs[0], django_port=stubs[1], routes=False)
    status, body, headers = _get(port, VIEWPORT)
    assert (status, body["from"]) == (200, "django")
    assert "X-BikeMapy-Upstream" not in headers


def test_a_burst_beyond_the_limit_is_throttled_with_json(nginx: int) -> None:
    answers = [_get(nginx, VIEWPORT) for _ in range(80)]
    throttled = [answer for answer in answers if answer[0] == 429]
    assert throttled, "60 burst + 2 r/s must throttle 80 immediate requests"
    _, body, headers = throttled[0]
    assert body == {"detail": "Request was throttled."}
    assert headers["Retry-After"] == "1"
    assert answers[0][0] == 200


def _statuses_from(port: int, clients: list[str]) -> list[int]:
    return [_raw(port, VIEWPORT, headers={"CF-Connecting-IP": client})[0] for client in clients]


def test_the_addresses_of_one_ipv6_64_share_a_limit(nginx: int) -> None:
    # Spelled out and compressed, 70 addresses of 2001:db8:1:2::/64.
    one_64 = [f"2001:db8:1:2:{i:x}:0:0:1" for i in range(35)]
    one_64 += [f"2001:db8:1:2::{i:x}" for i in range(1, 36)]
    assert 429 in _statuses_from(nginx, one_64)
    assert _statuses_from(nginx, ["2001:db8:1:3::1", "2001:db8:1::1"]) == [200, 200]


def test_ipv4_addresses_keep_a_limit_each(nginx: int) -> None:
    clients = [f"203.0.113.{i}" for i in range(1, 71)] + ["::ffff:198.51.100.1"] * 2
    assert set(_statuses_from(nginx, clients)) == {200}


def test_the_snapshot_pointer_is_public_json_cached_for_a_minute(nginx: int) -> None:
    status, body, headers = _raw(nginx, "/snapshot/current.json")
    assert status == 200 and json.loads(body) == {"version": SNAPSHOT_VERSION}
    assert headers["Content-Type"] == "application/json"
    assert headers["Cache-Control"] == "public, max-age=60"
    assert headers["Access-Control-Allow-Origin"] == "*"


def test_snapshot_versions_are_cached_for_a_day_and_serve_ranges_to_any_origin(nginx: int) -> None:
    path = f"/snapshot/v/{SNAPSHOT_VERSION}/routes.pmtiles"
    status, body, headers = _raw(
        nginx, path, headers={"Range": "bytes=10-19", "Origin": "https://bikemapy.cz"}
    )
    assert status == 206 and body == SNAPSHOT_TILES[10:20]
    assert headers["Content-Range"] == f"bytes 10-19/{len(SNAPSHOT_TILES)}"
    assert headers["Content-Type"] == "application/vnd.pmtiles"
    assert headers["Cache-Control"] == "public, max-age=86400"
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert "Content-Range" in headers["Access-Control-Expose-Headers"]
    assert headers["ETag"]
    status, body, headers = _raw(nginx, f"/snapshot/v/{SNAPSHOT_VERSION}/ids.json")
    assert status == 200 and body == b"[]"
    assert headers["Content-Type"] == "application/json"


def test_snapshot_range_preflights_are_answered(nginx: int) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{nginx}/snapshot/v/{SNAPSHOT_VERSION}/routes.pmtiles",
        method="OPTIONS",
        headers={"Origin": "https://bikemapy.cz", "Access-Control-Request-Headers": "range"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 204
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        assert "Range" in response.headers["Access-Control-Allow-Headers"]


@pytest.mark.parametrize(
    "path",
    [
        "/snapshot/v/fedcba9876543210/routes.pmtiles",
        "/snapshot/.lock",
        "/snapshot/",
        f"/snapshot/v/{SNAPSHOT_VERSION}/",
        f"/snapshot/v/{SNAPSHOT_VERSION}/other.json",
        "/snapshot/v/0123/routes.pmtiles",
    ],
)
def test_nothing_else_in_the_snapshot_directory_is_served(nginx: int, path: str) -> None:
    status, _, headers = _raw(nginx, path)
    assert status == 404
    # A missing version must not stay cached for a year.
    assert "Cache-Control" not in headers
