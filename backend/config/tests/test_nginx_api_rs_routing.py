"""The production Nginx config routes api-rs reads and falls back to Django.

Runs the real deploy/nginx.conf and deploy/nginx-api-rs.conf with the upstream
names pointed at stub servers. Needs the nginx binary; CI installs it in the
"Rust read API" job.
"""

from __future__ import annotations

import json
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
            query = parse_qs(urlsplit(self.path).query)
            status = 200
            if name == "api-rs" and any(query.get("search", [""])[0].strip() for _ in [0]):
                status = 501
            if name == "api-rs" and query.get("zoom") == ["bad"]:
                status = 400
            body = json.dumps({"from": name, "path": urlsplit(self.path).path}).encode()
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
    pid = f"pid {tmp_path / 'nginx.pid'};"
    return [NGINX, "-p", str(tmp_path), "-c", str(tmp_path / "nginx.conf"), "-g", pid, *extra]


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
    config = (DEPLOY / "nginx.conf").read_text()
    assert "include /etc/nginx/bikemapy.d/*.conf;" in config
    config = (
        config.replace("/etc/nginx/bikemapy.d", str(snippets))
        .replace("/etc/nginx/proxy_params", str(DEPLOY / "proxy_params"))
        .replace("http://backend:8000", f"http://127.0.0.1:{django_port}")
        .replace("listen 80;", f"listen 127.0.0.1:{port};")
        .replace("access_log /dev/stdout json;", "access_log off;")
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


def _get(port: int, path: str) -> tuple[int, dict[str, object], Message]:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.load(response), response.headers
    except urllib.error.HTTPError as error:
        return error.code, json.load(error), error.headers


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


def test_client_errors_from_api_rs_pass_through(nginx: int) -> None:
    status, body, _ = _get(nginx, "/api/v1/routes/viewport/?zoom=bad")
    assert (status, body["from"]) == (400, "api-rs")


def test_other_api_paths_stay_on_django(nginx: int) -> None:
    status, body, _ = _get(nginx, "/api/v1/routes/?page=2")
    assert (status, body["from"]) == (200, "django")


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
    assert throttled, "60 burst + 5 r/s must throttle 80 immediate requests"
    _, body, headers = throttled[0]
    assert body == {"detail": "Request was throttled."}
    assert headers["Retry-After"] == "1"
    assert answers[0][0] == 200
