"""The Rust read API (api-rs/) answers the same as Django for what it serves.

Opt-in: set ``BIKEMAPY_API_RS_BIN`` to a built ``bikemapy-api`` binary and run
``pytest -m rust_parity`` on PostGIS. The binary reads the committed rows of the
test database, so these tests use real transactions.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from email.message import Message
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings as django_settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import connection
from django.test import Client, override_settings

from apps.catalogue.fields import _GIS_AVAILABLE
from apps.catalogue.models import (
    Category,
    ForumAuthor,
    ForumPost,
    ForumThread,
    LoopStatus,
    ModerationDecision,
    ProcessingStatus,
    Route,
    RouteCategory,
    RouteSource,
    RouteSourceMerge,
    SimilarityRelationship,
)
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


READER = ("bikemapy_parity_reader", "parity-reader-password")


def _create_reader() -> None:
    """The read-only role of deploy/api-rs-reader.sql, which every test runs as,
    so a table api-rs reads without a grant fails here."""

    sql = (Path(__file__).parents[4] / "deploy" / "api-rs-reader.sql").read_text()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('api_rs.reader', %s, false), "
            "set_config('api_rs.password', %s, false)",
            READER,
        )
        cursor.execute(sql)


@contextmanager
def _serve(ready: str = "/health/ready/", **extra_env: str) -> Iterator[str]:
    """Run the binary against the test database as the read-only role, with
    `extra_env` on top."""

    _create_reader()
    settings = connection.settings_dict
    port = _free_port()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("POSTGRES_", "SPATIAL_", "GPX_", "DJANGO_"))
        and key != "DATABASE_URL"
    }
    env.update(
        API_RS_BIND=f"127.0.0.1:{port}",
        API_RS_LOG="warn",
        # What pytest-django allows: the settings' hosts plus the test client's.
        DJANGO_ALLOWED_HOSTS=",".join([*django_settings.ALLOWED_HOSTS]),
        POSTGRES_HOST=settings["HOST"] or "localhost",
        POSTGRES_PORT=str(settings["PORT"] or 5432),
        POSTGRES_DB=settings["NAME"],
        POSTGRES_USER=READER[0],
        POSTGRES_PASSWORD=READER[1],
        **extra_env,
    )
    process = subprocess.Popen([BINARY], env=env)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                with urllib.request.urlopen(base + ready, timeout=2) as response:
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


@pytest.fixture
def rust_api() -> Iterator[str]:
    with _serve() as base:
        yield base


PRAGUE = ZoneInfo("Europe/Prague")


def _route(
    slug: str,
    coordinates: list[list[float]],
    *,
    author: str = "parity-author",
    forum_title: str = "",
    locality: str = "",
    posted_at: datetime | None = None,
    distance_m: str = "10000.00",
    ascent_m: str = "100.00",
    loop_status: str = LoopStatus.UNKNOWN,
    thread: ForumThread | None = None,
    storage_key: str | None = None,
    elevation_profile: list[dict[str, float]] | None = None,
    full_geometry: bool = True,
    **titles: str,
) -> Route:
    forum_author, _ = ForumAuthor.objects.get_or_create(username=author)
    if thread is None:
        thread = ForumThread.objects.create(
            url=f"https://bikeforum.example/thread/{slug}",
            title=forum_title or f"Thread {slug}",
            locality=locality,
        )
    post = ForumPost.objects.create(
        thread=thread,
        author=forum_author,
        url=f"https://bikeforum.example/thread/{slug}#post-1",
        posted_at=posted_at,
    )
    route = Route.objects.create(slug=slug, lifecycle="published", **titles)
    source, _ = register_source(route=route, post=post, mapy_url=f"https://mapy.com/s/{slug}")
    line = {"type": "LineString", "coordinates": coordinates}
    version, _ = record_route_version(
        source=source,
        checksum=f"parity-{slug}",
        storage_key=f"gpx/parity-{slug}.gpx" if storage_key is None else storage_key,
        normalized_geometry=line if full_geometry else None,
        distance_m=Decimal(distance_m),
        ascent_m=Decimal(ascent_m),
        elevation_profile=elevation_profile or [],
        loop_status=loop_status,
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


def _rust(
    base: str, query: str, path: str = VIEWPORT, headers: dict[str, str] | None = None
) -> tuple[int, Any, Message]:
    query = _encoded(query)
    # The Host Django's test client sends, for the absolute pagination links.
    request = urllib.request.Request(
        f"{base}{path}?{query}", headers={"Host": "testserver", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response), response.headers
    except urllib.error.HTTPError as error:
        return error.code, json.load(error), error.headers


def _differences(rust: Any, django: Any, path: str = "") -> list[str]:
    """Where two JSON documents differ, for a readable failure."""

    if isinstance(rust, dict) and isinstance(django, dict):
        return [
            difference
            for key in sorted(rust.keys() | django.keys())
            for difference in _differences(rust.get(key), django.get(key), f"{path}.{key}")
        ]
    if isinstance(rust, list) and isinstance(django, list) and len(rust) == len(django):
        return [
            difference
            for index, (a, b) in enumerate(zip(rust, django, strict=True))
            for difference in _differences(a, b, f"{path}[{index}]")
        ]
    return [] if rust == django else [f"{path}: rust={rust!r} django={django!r}"]


def _assert_same(
    rust_api: str, path: str, django: Any, *, headers: dict[str, str] | None = None
) -> None:
    """Status, bytes (so ETags too) and the cache headers, against a Django response."""

    request = urllib.request.Request(
        rust_api + path, headers={"Host": "testserver", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status, body, answer = response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        status, body, answer = error.code, error.read(), error.headers
    assert status == django.status_code
    if body != django.content:
        rust_json, django_json = json.loads(body), django.json()
        assert rust_json == django_json, _differences(rust_json, django_json)[:5]
        at = next(
            (
                i
                for i, pair in enumerate(zip(body, django.content, strict=False))
                if pair[0] != pair[1]
            ),
            min(len(body), len(django.content)),
        )
        window = slice(max(0, at - 80), at + 80)
        raise AssertionError(
            f"same JSON, other bytes at {at}: {body[window]!r} != {django.content[window]!r}"
        )
    for name in ("Content-Type", "Cache-Control", "ETag"):
        assert (name, answer.get(name)) == (name, django.get(name))


def _encoded(query: str) -> str:
    """Percent-encode spaces and non-ASCII text; keep existing escapes."""

    return urllib.parse.quote(query, safe="=&%+")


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
    _assert_same(rust_api, f"{VIEWPORT}?{_encoded(query)}", django)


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


@pytest.fixture
def filter_catalogue(catalogue: None) -> dict[str, int]:
    """Routes that each filter, and the merged-source paths, tell apart."""

    lake = _route(
        "lake-loop",
        [[16.5, 49.23], [16.52, 49.25], [16.5, 49.23]],
        display_title="Okruh kolem přehrady",
        author="Pepa",
        locality="Brno-venkov",
        posted_at=datetime(2020, 6, 1, 12, tzinfo=PRAGUE),
        distance_m="25000.00",
        ascent_m="300.00",
        loop_status=LoopStatus.LOOP,
    )
    mtb = Category.objects.create(name="MTB", slug="mtb")
    RouteCategory.objects.create(route=lake, category=mtb)
    RouteSource.objects.filter(route=lake).update(source_status="available")
    # 23:30 on New Year's Eve in Prague, already the next day in UTC.
    _route(
        "new-year",
        [[16.58, 49.05], [16.6, 49.08]],
        generated_title="Hill climb Kohoutovice",
        author="Jana",
        posted_at=datetime(2020, 12, 31, 23, 30, tzinfo=PRAGUE),
        distance_m="18000.50",
        ascent_m="450.00",
    )
    _route(
        "after-new-year",
        [[16.62, 49.05], [16.64, 49.08]],
        display_title="Silvestrovská",
        author="Jana",
        posted_at=datetime(2021, 1, 1, 0, 30, tzinfo=PRAGUE),
        loop_status=LoopStatus.POINT_TO_POINT,
    )
    _route(
        "karst",
        [[16.7, 49.27], [16.72, 49.29]],
        display_title="Na kole",
        thread_title="Moravský kras",
    )
    target = _route("merge-target", [[16.66, 49.1], [16.68, 49.12]], display_title="Cíl")
    duplicate = _route(
        "merged-away",
        [[14.0, 50.0], [14.1, 50.1]],
        display_title="Duplicate",
        author="Karel",
        forum_title="Jizerky výlet",
    )
    retired = _route(
        "retired-merge",
        [[14.2, 50.0], [14.3, 50.1]],
        display_title="Retired",
        author="Inactive",
        forum_title="Šumava",
    )
    RouteSourceMerge.objects.create(
        canonical_route=target, source=duplicate.sources.get(), reason="test"
    )
    RouteSourceMerge.objects.create(
        canonical_route=target, source=retired.sources.get(), reason="test", active=False
    )
    lake_thread = lake.sources.get().posts.get().thread_id
    return {"thread": lake_thread}


@pytest.mark.parametrize(
    "filters",
    [
        # Search: route titles, thread title and locality, author, merged sources.
        "search=přehrady",
        "search=okruh kolem",
        "search=Hill clim",
        "search=Moravský kras",
        "search=Brno",
        "search=pepa",
        "search=Jizerky",
        "search=Šumava",
        "search=sumav",
        "search=prehrad OKRUH",
        "search=ohoutovic",
        "search=pep",
        "search=100% _",
        'search="kolem přehrady" -kras',
        "search=Kohoutovice&limit=0",
        "search=okruh&limit=1",
        # Exact author, direct and actively merged.
        "author=PEPA",
        "author=Karel",
        "author=Inactive",
        # Year in Django's time zone.
        "year=2020",
        "year=2021",
        "year=1990",
        "category=mtb",
        "category=missing",
        "min_distance_m=20000",
        "max_distance_m=18000.5",
        "min_distance_m=18000.51",
        "min_ascent_m=150&max_ascent_m=400",
        # Aliases and the other filters apply once a viewport filter is present.
        "min_distance=20000",
        "search=a&min_distance=20000",
        "author=Jana&elevation_min=400",
        "author=Jana&loop_status=point_to_point",
        "category=mtb&source_status=unknown",
        "category=mtb&source_status=available",
        "thread={thread}",
        "thread={thread}&max_distance_m=1",
        # Errors, in Django's order.
        "year=1989",
        "year=abc",
        "search=" + "a" * 201,
        "search=x&max_elevation=high&thread=x",
        "search=x&min_distance_m=%20",
        "thread=seven",
        "year=1989&limit=-1",
    ],
)
def test_filtered_viewport_matches_django(
    rust_api: str, filter_catalogue: dict[str, int], filters: str
) -> None:
    query = f"{BRNO}&zoom=12&{filters.format(**filter_catalogue)}"
    django = Client().get(f"{VIEWPORT}?{_encoded(query)}")
    _assert_same(rust_api, f"{VIEWPORT}?{_encoded(query)}", django)


def test_the_filtered_viewports_tell_the_routes_apart(
    rust_api: str, filter_catalogue: dict[str, int]
) -> None:
    def slugs(filters: str) -> list[str]:
        _, body, _ = _rust(rust_api, f"{BRNO}&zoom=12&{filters}")
        return sorted(route["slug"] for route in body["routes"])

    assert slugs("search=Jizerky") == ["merge-target"]
    assert slugs("author=Inactive") == []
    assert slugs("year=2020") == ["lake-loop", "new-year"]
    assert slugs("year=2021") == ["after-new-year"]
    assert slugs("search=Moravský kras") == ["karst"]
    # Half-typed and without accents; every word has to match.
    assert slugs("search=moravsk kra") == ["karst"]
    assert slugs("search=moravsky KRAS") == ["karst"]
    assert slugs("search=moravsky xyzzy") == []
    # A word has to begin a word: "les" must not find "singlespeed".
    assert slugs("search=oravsk") == []
    assert slugs("min_distance_m=18000.5") == ["lake-loop", "new-year"]
    assert slugs("min_distance_m=18000.51") == ["lake-loop"]


THREADS = "/api/v1/routes/threads/"


@pytest.fixture
def thread_catalogue(filter_catalogue: dict[str, int]) -> dict[str, int]:
    """Adds a thread with several routes, review badges and checked sources."""

    lake = Route.objects.get(slug="lake-loop")
    lake_thread = ForumThread.objects.get(pk=filter_catalogue["thread"])
    _route(
        "lake-second",
        [[16.54, 49.2], [16.56, 49.22]],
        display_title="Druhý okruh",
        author="Pepa",
        thread=lake_thread,
        posted_at=datetime(2020, 6, 2, 8, tzinfo=PRAGUE),
        distance_m="12345.60",
    )
    _route(
        "lake-third",
        [[16.4, 49.3], [16.45, 49.35]],
        display_title="Třetí",
        thread=lake_thread,
        posted_at=datetime(2020, 6, 3, 8, tzinfo=PRAGUE),
    )
    for route, passed in ((lake, True), (Route.objects.get(slug="karst"), False)):
        ModerationDecision.objects.create(
            route=route,
            action=ModerationDecision.Action.REVIEW,
            reason="test",
            metadata={
                "technical_validity": True,
                "source_context": True,
                "content_suitability": passed,
            },
        )
    RouteSource.objects.filter(route__slug="karst").update(
        last_checked_at=datetime(2024, 3, 31, 1, 30, 15, 123456, tzinfo=PRAGUE),
        last_successful_check_at=datetime(2024, 1, 15, 9, tzinfo=PRAGUE),
    )
    Category.objects.create(name="Asfalt", slug="asfalt", description="Silnice")
    RouteCategory.objects.create(route=lake, category=Category.objects.get(slug="asfalt"))
    return filter_catalogue


@pytest.mark.parametrize(
    "query",
    [
        "",
        "page_size=3",
        "page_size=3&page=2",
        "page_size=3&page=last",
        "page_size=3&page=2&search=a&z=1&a=%C5%99+x",
        "page_size=1000",
        "page_size=0",
        "page_size=abc",
        "page=",
        "near=16.55,49.21",
        "near=16.55,49.21&page_size=2&page=2",
        "near=%2016.55%20,49.21",
        "search=okruh",
        "author=pepa",
        "year=2020&min_distance_m=12000",
        "thread={thread}",
        "loop_status=loop",
        "category=asfalt",
        f"{BRNO}",
        "west=16.5&south=49&east=16.6&north=49.25&page_size=1",
        "west=1&south=1&east=1",
        # Errors: 400 in Django's order, 404 for a page that is not there.
        "page=99",
        "page=0",
        "page=1.0",
        "near=16.55",
        "near=a,b",
        "near=200,0",
        "near=16,49&year=x",
        "year=1800&page=99",
        "west=abc&south=1&east=2&north=3",
        "min_elevation=x",
    ],
)
def test_threads_match_django(rust_api: str, thread_catalogue: dict[str, int], query: str) -> None:
    query = _encoded(query.format(**thread_catalogue))
    django = Client().get(f"{THREADS}?{query}")
    _assert_same(rust_api, f"{THREADS}?{query}", django)


def test_thread_links_follow_the_forwarded_scheme(
    rust_api: str, thread_catalogue: dict[str, int]
) -> None:
    query = "page_size=2&page=2"
    # A Host header, as nginx sends: without one Django would add the port.
    django = Client().get(
        f"{THREADS}?{query}", HTTP_HOST="testserver", HTTP_X_FORWARDED_PROTO="https"
    )
    _, body, _ = _rust(rust_api, query, THREADS, {"X-Forwarded-Proto": "https"})
    assert body == django.json()
    assert body["next"].startswith("https://testserver/")


def test_the_thread_groups_cover_multi_route_threads_and_summaries(
    rust_api: str, thread_catalogue: dict[str, int]
) -> None:
    _, body, _ = _rust(rust_api, "page_size=100", THREADS)
    groups = {group["thread"]["id"]: group for group in body["results"]}
    lake = groups[thread_catalogue["thread"]]
    assert lake["route_count"] == 3
    assert lake["route"] is None
    assert (lake["min_distance_m"], lake["max_distance_m"]) == ("10000.00", "25000.00")
    singles = {g["route"]["slug"]: g["route"] for g in body["results"] if g["route"]}
    assert singles["merge-target"]["sources"][1]["posts"][0]["author"] == "Karel"
    assert singles["karst"]["reviewed"] is False
    assert singles["karst"]["sources"][0]["last_checked_at"] == "2024-03-31T01:30:15.123456+01:00"
    assert body["route_count"] == sum(group["route_count"] for group in body["results"])


ROUTES = "/api/v1/routes/"


@pytest.mark.parametrize(
    "query",
    [
        "",
        "page_size=4",
        "page_size=4&page=2",
        "page_size=4&page=last&b=%C5%99",
        "page_size=0",
        "page=",
        # Search orders by rank, then the latest update; near is then not read.
        "search=okruh",
        "search=Brno",
        "search=okruh kolem přehrady",
        "search=okruh&near=x",
        "near=16.55,49.21",
        "near=16.55,49.21&page_size=3&page=2",
        "near=14.05,50.05&loop_status=unknown",
        "author=Jana",
        "year=2020",
        "min_distance=12000&max_ascent_m=350",
        "category=mtb",
        "thread={thread}",
        "source_status=available",
        f"{BRNO}",
        "west=16.5&south=49&east=16.6&north=49.25",
        # Errors: the filters before near, then 404 for a missing page.
        "near=x",
        "near=200,0",
        "year=x&near=x",
        "max_distance=far",
        "page=9",
        "page=-1",
    ],
)
def test_route_list_matches_django(
    rust_api: str, thread_catalogue: dict[str, int], query: str
) -> None:
    query = _encoded(query.format(**thread_catalogue))
    django = Client().get(f"{ROUTES}?{query}")
    _assert_same(rust_api, f"{ROUTES}?{query}", django)


def test_the_route_list_orders_by_rank_and_nearness(
    rust_api: str, thread_catalogue: dict[str, int]
) -> None:
    def slugs(query: str) -> list[str]:
        _, body, _ = _rust(rust_api, query, ROUTES)
        return [route["slug"] for route in body["results"]]

    # Equal ranks fall back to the latest update.
    assert slugs("search=okruh") == ["lake-second", "lake-loop"]
    assert slugs("near=14.05,50.05&page_size=1") == ["merged-away"]
    assert len(slugs("page_size=100")) == 13


@pytest.fixture
def detail_catalogue(thread_catalogue: dict[str, int]) -> dict[str, str]:
    """Variants (public, hidden, duplicated both ways), a profile, no GPX."""

    routes = {route.slug: route for route in Route.objects.all()}
    variant = SimilarityRelationship.RelationshipType.VARIANT
    for a, b, kind, score in (
        ("lake-loop", "lake-second", variant, "0.8125"),
        ("lake-third", "lake-loop", variant, None),
        ("lake-second", "lake-loop", variant, "0.5000"),
        ("lake-loop", "hidden", variant, "0.9000"),
        ("lake-loop", "karst", SimilarityRelationship.RelationshipType.SUSPECTED_DUPLICATE, "1"),
    ):
        SimilarityRelationship.objects.create(
            route_a=routes[a],
            route_b=routes[b],
            relationship_type=kind,
            similarity_score=None if score is None else Decimal(score),
        )
    _route(
        "profiled",
        [[16.6, 49.2], [16.61234567890123, 49.21]],
        display_title="S profilem",
        storage_key="",
        elevation_profile=[
            {"distance_m": 0.0, "elevation_m": 210.5},
            {"distance_m": 1234.5, "elevation_m": 230.25},
        ],
    )
    return {
        slug: str(route.pk)
        for slug, route in {**routes, "profiled": Route.objects.get(slug="profiled")}.items()
    }


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/routes/{lake-loop}/",
        "/api/v1/routes/{lake-loop}/?include=geometry",
        "/api/v1/routes/{lake-second}/",
        "/api/v1/routes/{lake-third}/?include=x,%20geometry",
        "/api/v1/routes/{merge-target}/",
        "/api/v1/routes/{karst}/",
        "/api/v1/routes/{profiled}/?include=geometry",
        "/api/v1/routes/{precise}/?include=geometry&include=other",
        "/api/v1/routes/by-slug/lake-loop/",
        "/api/v1/routes/by-slug/profiled/?include=geometry",
        # 404 for a missing, hidden or unknown route.
        "/api/v1/routes/{hidden}/",
        "/api/v1/routes/00000000-0000-4000-8000-000000000000/",
        "/api/v1/routes/by-slug/hidden/",
        "/api/v1/routes/by-slug/no-such-route/",
    ],
)
def test_route_detail_matches_django(
    rust_api: str, detail_catalogue: dict[str, str], path: str
) -> None:
    for slug, route_id in detail_catalogue.items():
        path = path.replace(f"{{{slug}}}", route_id)
    django = Client().get(path, HTTP_HOST="testserver")
    _assert_same(rust_api, path, django)


def test_the_route_detail_covers_variants_profiles_and_links(
    rust_api: str, detail_catalogue: dict[str, str]
) -> None:
    _, lake, _ = _rust(rust_api, "", f"/api/v1/routes/{detail_catalogue['lake-loop']}/")
    assert [(v["slug"], v["similarity_score"]) for v in lake["variants"]] == [
        ("lake-second", "0.8125"),
        ("lake-third", None),
    ]
    assert lake["gpx_download_url"].endswith(f"/api/v1/routes/{detail_catalogue['lake-loop']}/gpx/")
    assert lake["geometry"] is None and lake["elevation_profile"] is None
    with_geometry = "include=geometry"
    profiled_path = f"/api/v1/routes/{detail_catalogue['profiled']}/"
    _, profiled, _ = _rust(rust_api, with_geometry, profiled_path)
    assert profiled["gpx_download_url"] is None
    assert profiled["elevation_profile"][1] == {"distance_m": 1234.5, "elevation_m": 230.25}
    assert profiled["geometry"]["coordinates"][1][0] == 16.61234567890123


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/routes/0B9F3A52-6C1E-4C3E-9A8E-2F1D4C5B6A7E/",
        "/api/v1/routes/by-slug/p%C5%99ehrada/",
    ],
)
def test_paths_django_would_not_match_are_left_to_it(rust_api: str, path: str) -> None:
    status, _, _ = _rust(rust_api, "", path)
    assert status == 501


def test_the_api_root_matches_django_byte_for_byte(rust_api: str) -> None:
    django = Client().get("/api/v1/")
    with urllib.request.urlopen(rust_api + "/api/v1/", timeout=10) as response:
        assert response.status == django.status_code
        assert response.read() == django.content
        assert response.headers["Content-Type"] == django["Content-Type"]


@pytest.fixture
def geometry_catalogue(detail_catalogue: dict[str, str]) -> dict[str, str]:
    """Adds a public route whose approved version lost its full geometry."""

    bare = _route(
        "bare", [[16.6, 49.2], [16.7, 49.3]], display_title="Bez geometrie", full_geometry=False
    )
    return {**detail_catalogue, "bare": str(bare.pk)}


def _ids(path: str, ids: dict[str, str]) -> str:
    for slug, route_id in ids.items():
        path = path.replace(f"{{{slug}}}", route_id)
    return path


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/routes/{precise}/geometry/",
        "/api/v1/routes/{override}/geometry/",
        "/api/v1/routes/{generated}/geometry/",
        "/api/v1/routes/{profiled}/geometry/",
        "/api/v1/routes/{lake-loop}/geometry/",
        # 404 with the ValidationError messages.
        "/api/v1/routes/{bare}/geometry/",
        "/api/v1/routes/{hidden}/geometry/",
        "/api/v1/routes/00000000-0000-4000-8000-000000000000/geometry/",
    ],
)
def test_route_geometry_matches_django(
    rust_api: str, geometry_catalogue: dict[str, str], path: str
) -> None:
    path = _ids(path, geometry_catalogue)
    _assert_same(rust_api, path, Client().get(path))


def test_route_geometry_keeps_full_precision(
    rust_api: str, geometry_catalogue: dict[str, str]
) -> None:
    _, body, _ = _rust(rust_api, "", f"/api/v1/routes/{geometry_catalogue['profiled']}/geometry/")
    assert body["geometry"]["coordinates"][1][0] == 16.61234567890123
    _, bare, _ = _rust(rust_api, "", f"/api/v1/routes/{geometry_catalogue['bare']}/geometry/")
    assert bare == {"detail": "['public route has no geometry']"}


def _raw(base: str, path: str, proto: str | None = None) -> tuple[int, bytes, Message]:
    headers = {"Host": "testserver"}
    if proto:
        headers["X-Forwarded-Proto"] = proto
    request = urllib.request.Request(base + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


GPX_HEADERS = ("Content-Type", "Content-Disposition", "X-Accel-Redirect", "Cache-Control")


@pytest.fixture
def gpx_catalogue(detail_catalogue: dict[str, str], tmp_path: Path) -> Iterator[dict[str, str]]:
    """GPX payloads on disk: present, missing, unsafe keys, awkward names."""

    routes = dict(detail_catalogue)
    for slug, key in (
        ("odd-name", "gpx/trasa č. 1 (final)+.gpx"),
        ("escaping", "../outside.gpx"),
        ("absolute", str(tmp_path / "absolute.gpx")),
        ("dotted", "gpx/./parity-dotted.gpx"),
    ):
        routes[slug] = str(_route(slug, [[16.6, 49.2], [16.7, 49.3]], storage_key=key).pk)
    media = tmp_path / "media"
    (tmp_path / "outside.gpx").write_bytes(b"<gpx>outside</gpx>")
    (tmp_path / "absolute.gpx").write_bytes(b"<gpx>absolute</gpx>")
    with override_settings(MEDIA_ROOT=media):
        for name, payload in (
            ("gpx/parity-lake-loop.gpx", b'<?xml version="1.0"?><gpx>lake</gpx>'),
            ("gpx/parity-precise.gpx", b"<gpx>precise</gpx>"),
            ("gpx/trasa č. 1 (final)+.gpx", "<gpx>č</gpx>".encode()),
            ("gpx/parity-dotted.gpx", b"<gpx>dotted</gpx>"),
        ):
            assert default_storage.save(name, ContentFile(payload)) == name
        yield {**routes, "media": str(media)}


GPX_PATHS = [
    "/api/v1/routes/{lake-loop}/gpx/",
    "/api/v1/routes/{precise}/gpx/",
    "/api/v1/routes/{odd-name}/gpx/",
    "/api/v1/routes/{dotted}/gpx/",
    # 404: no file, no key, unsafe keys, no public route.
    "/api/v1/routes/{override}/gpx/",
    "/api/v1/routes/{profiled}/gpx/",
    "/api/v1/routes/{escaping}/gpx/",
    "/api/v1/routes/{absolute}/gpx/",
    "/api/v1/routes/{hidden}/gpx/",
    "/api/v1/routes/00000000-0000-4000-8000-000000000000/gpx/",
]


@pytest.mark.parametrize("internal_redirect", [True, False], ids=["x-accel", "file"])
def test_gpx_downloads_match_django(gpx_catalogue: dict[str, str], internal_redirect: bool) -> None:
    media = gpx_catalogue["media"]
    flag = "true" if internal_redirect else "false"
    with (
        _serve(DJANGO_MEDIA_ROOT=media, GPX_INTERNAL_REDIRECT=flag) as base,
        override_settings(MEDIA_ROOT=media, GPX_INTERNAL_REDIRECT=internal_redirect),
    ):
        for template in GPX_PATHS:
            path = _ids(template, gpx_catalogue)
            django = Client().get(path)
            content = (
                b"".join(django.streaming_content)  # type: ignore[attr-defined]
                if django.streaming
                else django.content
            )
            status, body, headers = _raw(base, path)
            assert (template, status) == (template, django.status_code)
            assert (template, body) == (template, content)
            for name in GPX_HEADERS:
                assert (template, name, headers.get(name)) == (template, name, django.get(name))


def test_gpx_downloads_serve_and_hand_off_the_payloads(gpx_catalogue: dict[str, str]) -> None:
    lake = f"/api/v1/routes/{gpx_catalogue['lake-loop']}/gpx/"
    odd = f"/api/v1/routes/{gpx_catalogue['odd-name']}/gpx/"
    media = gpx_catalogue["media"]
    with _serve(DJANGO_MEDIA_ROOT=media, GPX_INTERNAL_REDIRECT="true") as base:
        status, body, headers = _raw(base, odd)
        assert (status, body) == (200, b"")
        assert headers["X-Accel-Redirect"] == (
            "/_protected_gpx/gpx/trasa%20%C4%8D.%201%20%28final%29%2B.gpx"
        )
        assert headers["X-Content-Type-Options"] == "nosniff"
    with _serve(DJANGO_MEDIA_ROOT=media) as base:
        status, body, headers = _raw(base, lake)
        assert (status, body) == (200, b'<?xml version="1.0"?><gpx>lake</gpx>')
        assert headers["Content-Disposition"] == 'attachment; filename="lake-loop.gpx"'
        escaping = f"/api/v1/routes/{gpx_catalogue['escaping']}/gpx/"
        assert _raw(base, escaping)[:2] == (404, b'{"detail":"GPX download is unavailable."}')


SECURITY_HEADERS = (
    "Strict-Transport-Security",
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Cross-Origin-Opener-Policy",
    "X-Frame-Options",
)


@pytest.mark.parametrize("proto", ["https", "http"])
def test_security_headers_match_django_in_production(
    detail_catalogue: dict[str, str], proto: str
) -> None:
    paths = [
        "/api/v1/",
        "/api/v1/routes/?page_size=1",
        "/api/v1/routes/threads/",
        f"/api/v1/routes/{detail_catalogue['lake-loop']}/",
        f"/api/v1/routes/{detail_catalogue['lake-loop']}/geometry/",
        "/api/v1/routes/by-slug/no-such-route/",
        "/api/v1/routes/viewport/?west=16.5&south=49&east=16.8&north=49.3&zoom=12",
        "/api/v1/routes/viewport/?west=x",
    ]
    production = {
        "SECURE_HSTS_SECONDS": 31536000,
        "SECURE_HSTS_INCLUDE_SUBDOMAINS": True,
        "SECURE_HSTS_PRELOAD": True,
    }
    with _serve(DJANGO_DEBUG="false") as base, override_settings(**production):
        for path in paths:
            django = Client().get(path, HTTP_X_FORWARDED_PROTO=proto)
            request = urllib.request.Request(base + path, headers={"X-Forwarded-Proto": proto})
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    headers = response.headers
            except urllib.error.HTTPError as error:
                headers = error.headers
            for name in SECURITY_HEADERS:
                assert (path, name, headers.get(name)) == (path, name, django.get(name))


def test_debug_keeps_hsts_off(rust_api: str) -> None:
    request = urllib.request.Request(rust_api + "/api/v1/", headers={"X-Forwarded-Proto": "https"})
    with urllib.request.urlopen(request, timeout=10) as response:
        assert "Strict-Transport-Security" not in response.headers
        assert response.headers["X-Frame-Options"] == "DENY"


def _nginx_harness() -> Any:
    """The launcher of config/tests/test_nginx_api_rs_routing.py (not a package)."""

    path = Path(__file__).parents[3] / "config" / "tests" / "test_nginx_api_rs_routing.py"
    spec = importlib.util.spec_from_file_location("nginx_api_rs_routing", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.nginx
def test_through_nginx_each_read_comes_from_api_rs_as_django_answers_it(
    live_server: Any, detail_catalogue: dict[str, str], tmp_path: Path
) -> None:
    """The production Nginx routes, the real binary and Django side by side."""

    harness = _nginx_harness()
    if harness.NGINX is None:
        pytest.skip("requires the nginx binary")
    gpx = _route("nginx-gpx", [[16.91, 49.41], [16.93, 49.43]], storage_key=harness.GPX_KEY)
    django_base = live_server.url
    django_port = int(django_base.rsplit(":", 1)[1])
    nginx_dir = tmp_path / "nginx"
    nginx_dir.mkdir()
    media = nginx_dir / "media"
    lake = detail_catalogue["lake-loop"]
    reads = {
        "/api/v1/": "api-rs",
        "/api/v1/routes/?page_size=2": "api-rs",
        "/api/v1/routes/?search=okruh&page=1": "api-rs",
        "/api/v1/routes/threads/?near=16.55,49.21": "api-rs",
        f"/api/v1/routes/viewport/?{BRNO}&zoom=12": "api-rs",
        f"/api/v1/routes/viewport/?{BRNO}&zoom=12&author=pepa": "api-rs",
        f"/api/v1/routes/viewport/?{BRNO}&zoom=6": "api-rs",
        f"/api/v1/routes/{lake}/?include=geometry": "api-rs",
        f"/api/v1/routes/{lake}/geometry/": "api-rs",
        "/api/v1/routes/by-slug/lake-loop/": "api-rs",
        "/api/v1/routes/by-slug/no-such-route/": "api-rs",
        "/api/v1/routes/viewport/?zoom=x": "api-rs",
        # A path Django's converters would not match: api-rs answers 501, Django serves it.
        f"/api/v1/routes/{lake.upper()}/": "django",
        "/api/v1/routes/?page=1_0&page_size=1": "api-rs",
        # Forms only Python reads go to Django too.
        "/api/v1/routes/?min_distance_m=1_000": "django",
        "/api/v1/routes/?format=json": "django",
    }
    with (
        _serve(
            DJANGO_MEDIA_ROOT=str(media), GPX_INTERNAL_REDIRECT="true", DJANGO_DEBUG="false"
        ) as rust_base,
        override_settings(MEDIA_ROOT=media, GPX_INTERNAL_REDIRECT=True),
    ):
        rust_port = int(rust_base.rsplit(":", 1)[1])
        port = harness._start_nginx(
            nginx_dir, api_rs_port=rust_port, django_port=django_port, routes=True
        )
        try:
            proxy = f"http://127.0.0.1:{port}"
            for path, upstream in reads.items():
                status, body, headers = _raw(proxy, path)
                django_status, django_body, _ = _raw(django_base, path, proto="https")
                assert (path, headers["X-BikeMapy-Upstream"]) == (path, upstream)
                assert (path, status) == (path, django_status)
                if headers.get("Content-Type") == "application/json":
                    assert json.loads(body) == json.loads(django_body), path
                else:  # Django's own HTML 404 for a path no pattern matches.
                    assert body == django_body, path
            # Another host: api-rs leaves it to Django, which refuses it.
            request = urllib.request.Request(
                proxy + "/api/v1/routes/", headers={"Host": "evil.example"}
            )
            with pytest.raises(urllib.error.HTTPError) as refused:
                urllib.request.urlopen(request, timeout=10)
            assert refused.value.code == 400
            assert refused.value.headers["X-BikeMapy-Upstream"] == "django"
            status, body, headers = _raw(proxy, f"/api/v1/routes/{gpx.pk}/gpx/")
            assert (status, body) == (200, b"<gpx>payload</gpx>")
            assert headers["Content-Disposition"] == 'attachment; filename="nginx-gpx.gpx"'
            # Served by the internal location after api-rs's X-Accel-Redirect.
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert "X-Accel-Redirect" not in headers
        finally:
            subprocess.run(harness._nginx_args(nginx_dir, "-s", "stop"), check=False)


@pytest.mark.parametrize(
    "path",
    [
        # Python's int() and str.strip(), answered by api-rs itself.
        f"{ROUTES}?page=1_0&page_size=1",
        f"{ROUTES}?page_size=1_0",
        f"{ROUTES}?page_size=99999999999999999999",
        f"{ROUTES}?page=99999999999999999999",
        f"{ROUTES}?page=%201%20",
        f"{ROUTES}?year=99999999999999999999",
        f"{ROUTES}?year=2_020",
        f"{ROUTES}?thread=99999999999999999999",
        f"{ROUTES}?search=%1F",
        f"{THREADS}?search=%1C%1D",
        f"{THREADS}?near=%1F16.55,49.21%1E",
        f"{VIEWPORT}?{BRNO}&zoom=1_2",
        f"{VIEWPORT}?{BRNO}&zoom=99999999999999999999",
        f"{VIEWPORT}?{BRNO}&zoom=12&limit=99999999999999999999",
        f"{VIEWPORT}?{BRNO}&zoom=12&author=%1F",
        f"{VIEWPORT}?{BRNO}&zoom=12&min_distance=NaN123",
        f"{VIEWPORT}?{BRNO}&zoom=12&min_distance=--1",
    ],
)
def test_parameters_read_as_python_reads_them(
    rust_api: str, thread_catalogue: dict[str, int], path: str
) -> None:
    _assert_same(rust_api, path, Client().get(path))


@pytest.mark.parametrize(
    "path",
    [
        # Forms only Python reads, left to Django through nginx's 501 fallback.
        f"{ROUTES}?page_size=%EF%BC%95",
        f"{ROUTES}?year=%D9%A2%D9%A0%D9%A2%D9%A0",
        f"{ROUTES}?min_distance=1_000",
        f"{ROUTES}?min_distance=1e999999",
        f"{THREADS}?near=1_6,49",
        f"{VIEWPORT}?{BRNO}&zoom=%EF%BC%91%EF%BC%92",
        # DRF's format negotiation.
        f"{ROUTES}?format=json",
        # Path segments Django's converters would not match.
        "/api/v1/routes/%FF/",
        "/api/v1/routes/by-slug/%FF/",
        "/api/v1/routes/%FF/geometry/",
        "/api/v1/routes/%FF/gpx/",
        # More fields than DATA_UPLOAD_MAX_NUMBER_FIELDS.
        f"{ROUTES}?" + "&".join(f"f{index}=1" for index in range(1001)),
        # What PostgreSQL refuses, where Django fails: NUL, numeric overflow.
        f"{ROUTES}?search=a%00b",
        f"{ROUTES}?min_distance=1e-17000",
        # A raw path nginx's location matched decoded.
        "/api/v1/%72outes/",
        "/api/v1/routes/x/%67eometry/",
    ],
)
def test_what_only_django_reads_is_left_to_it(rust_api: str, path: str) -> None:
    status, _, _ = _raw(rust_api, path)
    assert status == 501


@pytest.mark.parametrize(
    ("headers", "answered"),
    [
        ({"Host": "evil.example"}, False),
        ({"Host": "testserver:8000"}, True),
        ({"Host": "TESTSERVER."}, True),
        ({"Accept": "application/xml"}, False),
        ({"Accept": "application/json; indent=4"}, False),
        ({"Accept": ""}, False),
        # With DEBUG (the binary's default here) browsers get the browsable API.
        ({"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}, False),
        ({"Accept": "*/*"}, True),
        ({"Accept": "application/json"}, True),
    ],
)
def test_hosts_and_formats_django_answers_differently_are_left_to_it(
    rust_api: str, headers: dict[str, str], answered: bool
) -> None:
    request = urllib.request.Request(rust_api + ROUTES, headers={"Host": "testserver", **headers})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    assert status == (200 if answered else 501)
    if answered:
        _assert_same(rust_api, ROUTES, Client().get(ROUTES, headers=headers), headers=headers)


@pytest.mark.parametrize("timeout", ["API_RS_STATEMENT_TIMEOUT_MS", "API_RS_REQUEST_TIMEOUT_MS"])
def test_database_failures_and_timeouts_answer_503_for_the_django_fallback(
    catalogue: None, timeout: str
) -> None:
    # Readiness itself needs longer than 1 ms of request time.
    with _serve(ready="/health/live/", **{timeout: "1"}) as base:
        query = "/api/v1/routes/threads/?search=okruh"
        status, body, _ = _raw(base, query)
        assert status == 503
        assert json.loads(body) == {"detail": "Service temporarily unavailable, try again later."}
        assert _raw(base, "/health/live/")[0] == 200


def test_health_survives_a_short_statement_timeout(catalogue: None) -> None:
    # The readiness probe needs no query beyond SELECT 1, which ends in time.
    with _serve(API_RS_STATEMENT_TIMEOUT_MS="1") as base:
        assert _raw(base, "/health/ready/")[0] == 200


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        # django-cors-headers answers preflights, DRF other OPTIONS (metadata).
        (
            "OPTIONS",
            ROUTES,
            {"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
        ),
        (
            "OPTIONS",
            ROUTES,
            {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        ),
        ("OPTIONS", ROUTES, {}),
        ("OPTIONS", "/api/v1/", {}),
        # `api_root` is `require_GET`.
        ("HEAD", "/api/v1/", {}),
    ],
)
def test_methods_django_answers_are_left_to_it(
    rust_api: str, method: str, path: str, headers: dict[str, str]
) -> None:
    request = urllib.request.Request(rust_api + path, method=method, headers=headers)
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=10)
    assert error.value.code == 405


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:5173",
        "http://localhost:5173/",
        "HTTP://localhost:5173",
        "http://localhost:5174",
    ],
)
def test_cors_origins_match_as_django_compares_them(
    rust_api: str, catalogue: None, origin: str
) -> None:
    headers = {"Origin": origin}
    django = Client().get(ROUTES, headers=headers)
    request = urllib.request.Request(rust_api + ROUTES, headers={"Host": "testserver", **headers})
    with urllib.request.urlopen(request, timeout=10) as response:
        rust = response.headers
    assert rust.get("Access-Control-Allow-Origin") == django.get("Access-Control-Allow-Origin")


def test_only_one_weak_prefix_is_read_from_if_none_match(rust_api: str, catalogue: None) -> None:
    etag = Client().get(ROUTES)["ETag"]
    for candidate, status in [(f"W/{etag}", 304), (f"W/W/{etag}", 200)]:
        django = Client().get(ROUTES, headers={"If-None-Match": candidate})
        request = urllib.request.Request(
            rust_api + ROUTES, headers={"Host": "testserver", "If-None-Match": candidate}
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                rust_status = response.status
        except urllib.error.HTTPError as error:
            rust_status = error.code
        assert rust_status == django.status_code == status, candidate


def test_line_separators_whole_coordinates_and_ties_match_django(catalogue: None) -> None:
    """U+2028 in titles (DRF escapes it), whole-number coordinates (Python floats
    in the geometry), and thread groups that tie on their update time."""

    route = _route(
        "whole",
        [[16.0, 49.2], [16.6, 49.00001], [0.00001, 49.25]],
        display_title="Okruh\u2028kolem\u2029Brna",
    )
    Route.objects.update(updated_at=datetime(2026, 1, 1, tzinfo=PRAGUE))
    with _serve() as base:
        for path in [
            ROUTES,
            f"{ROUTES}{route.id}/",
            f"{ROUTES}{route.id}/?include=geometry",
            f"{ROUTES}{route.id}/geometry/",
            f"{VIEWPORT}?{BRNO}&zoom=12",
            THREADS,
        ]:
            _assert_same(base, path, Client().get(path))
