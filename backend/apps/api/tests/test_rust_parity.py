"""The Rust read API (api-rs/) answers the same as Django for what it serves.

Opt-in: set ``BIKEMAPY_API_RS_BIN`` to a built ``bikemapy-api`` binary and run
``pytest -m rust_parity`` on PostGIS. The binary reads the committed rows of the
test database, so these tests use real transactions.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from decimal import Decimal
from email.message import Message
from typing import Any

import pytest
from django.db import connection
from django.test import Client

from apps.catalogue.fields import _GIS_AVAILABLE
from apps.catalogue.models import ForumAuthor, ForumPost, ForumThread, ProcessingStatus, Route
from apps.catalogue.services import approve_version, record_route_version, register_source

BINARY = os.environ.get("BIKEMAPY_API_RS_BIN", "")

pytestmark = [
    pytest.mark.rust_parity,
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(not BINARY, reason="set BIKEMAPY_API_RS_BIN to the built api-rs binary"),
    pytest.mark.skipif(not _GIS_AVAILABLE, reason="requires the PostGIS geometry backend"),
]

VIEWPORT = "/api/v1/routes/viewport/"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
def rust_api() -> Iterator[str]:
    settings = connection.settings_dict
    port = _free_port()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("POSTGRES_", "SPATIAL_")) and key != "DATABASE_URL"
    }
    env.update(
        API_RS_BIND=f"127.0.0.1:{port}",
        API_RS_LOG="warn",
        POSTGRES_HOST=settings["HOST"] or "localhost",
        POSTGRES_PORT=str(settings["PORT"] or 5432),
        POSTGRES_DB=settings["NAME"],
        POSTGRES_USER=settings["USER"],
        POSTGRES_PASSWORD=settings["PASSWORD"],
    )
    process = subprocess.Popen([BINARY], env=env)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                with urllib.request.urlopen(base + "/health/ready/", timeout=2) as response:
                    if response.status == 200:
                        break
            except OSError:
                pass
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("api-rs did not become ready")
            time.sleep(0.1)
        yield base
    finally:
        process.terminate()
        process.wait(timeout=10)


def _route(slug: str, coordinates: list[list[float]], **titles: str) -> Route:
    author, _ = ForumAuthor.objects.get_or_create(username="parity-author")
    thread = ForumThread.objects.create(
        url=f"https://bikeforum.example/thread/{slug}", title=f"Thread {slug}"
    )
    post = ForumPost.objects.create(
        thread=thread, author=author, url=f"https://bikeforum.example/thread/{slug}#post-1"
    )
    route = Route.objects.create(slug=slug, lifecycle="published", **titles)
    source, _ = register_source(route=route, post=post, mapy_url=f"https://mapy.com/s/{slug}")
    line = {"type": "LineString", "coordinates": coordinates}
    version, _ = record_route_version(
        source=source,
        checksum=f"parity-{slug}",
        storage_key=f"gpx/parity-{slug}.gpx",
        normalized_geometry=line,
        simplified_geometry=line,
        distance_m=Decimal("10000.00"),
        ascent_m=Decimal("100.00"),
        elevation_profile=[],
        technical_status=ProcessingStatus.VALID,
    )
    approve_version(version)
    return route


@pytest.fixture
def catalogue() -> None:
    _route(
        "precise",
        [[16.61234567, 49.21234567], [16.71234567, 49.25432198]],
        display_title="Display title",
    )
    _route(
        "override",
        [[16.55, 49.15], [16.65, 49.18], [16.7, 49.22]],
        display_title="Display",
        admin_title_override="Owner's title – Brno",
    )
    _route("generated", [[16.6, 49.1], [16.75, 49.28]], generated_title="Generated only")
    _route("far-away", [[14.4, 50.05], [14.5, 50.1]], display_title="Prague")
    hidden = _route("hidden", [[16.6, 49.2], [16.62, 49.22]], display_title="Hidden")
    Route.objects.filter(pk=hidden.pk).update(lifecycle="quarantined", quarantine_reason="test")


def _rust(base: str, query: str) -> tuple[int, Any, Message]:
    try:
        with urllib.request.urlopen(f"{base}{VIEWPORT}?{query}", timeout=10) as response:
            return response.status, json.load(response), response.headers
    except urllib.error.HTTPError as error:
        return error.code, json.load(error), error.headers


BRNO = "west=16.5&south=49.0&east=16.8&north=49.3"


@pytest.mark.parametrize(
    "query",
    [
        f"{BRNO}&zoom=12",
        f"{BRNO}&zoom=9",
        f"{BRNO}&zoom=3",
        f"{BRNO}&zoom=16",
        f"{BRNO}&zoom=12&limit=2",
        f"{BRNO}&zoom=12&limit=0",
        f"{BRNO}&zoom=12&search=",
        "west=12&south=48.5&east=19&north=51.1&zoom=7",
        "west=10&south=40&east=11&north=41&zoom=10",
        # Errors carry the same status and detail.
        "south=49&east=17&north=50&zoom=10",
        f"{BRNO}",
        "west=abc&south=49&east=17&north=50&zoom=10",
        "west=NaN&south=49&east=17&north=50&zoom=10",
        f"{BRNO}&zoom=1.5",
        f"{BRNO}&zoom=23",
        f"{BRNO}&zoom=12&limit=-1",
        "west=17&south=49&east=16&north=50&zoom=10",
        "west=-100&south=0&east=0&north=10&zoom=4",
    ],
)
def test_viewport_matches_django(rust_api: str, catalogue: None, query: str) -> None:
    django = Client().get(f"{VIEWPORT}?{query}")
    status, body, headers = _rust(rust_api, query)
    assert status == django.status_code
    assert body == django.json()
    if status == 200:
        assert headers.get("Cache-Control") == django["Cache-Control"]


def test_filtered_viewports_are_left_to_django(rust_api: str, catalogue: None) -> None:
    status, body, _ = _rust(rust_api, f"{BRNO}&zoom=12&search=brno")
    assert status == 501
    assert "Django" in body["detail"]


def test_matching_etag_answers_not_modified(rust_api: str, catalogue: None) -> None:
    url = f"{rust_api}{VIEWPORT}?{BRNO}&zoom=12"
    with urllib.request.urlopen(url, timeout=10) as response:
        etag = response.headers["ETag"]
    request = urllib.request.Request(url, headers={"If-None-Match": f"W/{etag}"})
    with pytest.raises(urllib.error.HTTPError) as answer:
        urllib.request.urlopen(request, timeout=10)
    assert answer.value.code == 304


def test_the_compared_viewports_cover_titles_truncation_and_hidden_routes(
    rust_api: str, catalogue: None
) -> None:
    _, full, _ = _rust(rust_api, f"{BRNO}&zoom=12")
    assert sorted(route["title"] for route in full["routes"]) == [
        "Display title",
        "Generated only",
        "Owner's title – Brno",
    ]
    assert full["truncated"] is False
    _, limited, _ = _rust(rust_api, f"{BRNO}&zoom=12&limit=2")
    assert len(limited["routes"]) == 2
    assert limited["truncated"] is True
