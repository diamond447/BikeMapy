# mypy: disable-error-code="import-untyped"
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.db import connection
from django.test import Client

from apps.catalogue.models import ForumAuthor, ForumPost, ForumThread, ProcessingStatus, Route
from apps.catalogue.services import approve_version, record_route_version, register_source

pytestmark = pytest.mark.django_db


def published_route(
    thread: ForumThread, name: str, longitude: float, distance_m: int, posted_day: int
) -> Route:
    author, _ = ForumAuthor.objects.get_or_create(username="rider")
    post = ForumPost.objects.create(
        thread=thread,
        author=author,
        url=f"{thread.url}#post-{name}",
        posted_at=datetime(2021, 5, posted_day, tzinfo=UTC),
    )
    route = Route.objects.create(slug=name, display_title=name, lifecycle="published")
    source, _ = register_source(route=route, post=post, mapy_url=f"https://mapy.com/s/{name}")
    line = {"type": "LineString", "coordinates": [[longitude, 49.2], [longitude + 0.05, 49.25]]}
    version, _ = record_route_version(
        source=source,
        checksum=name,
        storage_key=f"gpx/{name}.gpx",
        normalized_geometry=line,
        simplified_geometry=line,
        distance_m=Decimal(distance_m),
        ascent_m=Decimal("100"),
        technical_status=ProcessingStatus.VALID,
    )
    approve_version(version)
    return route


@pytest.fixture
def threads() -> dict[str, ForumThread]:
    brno = ForumThread.objects.create(
        url="https://bikeforum.example/brno", title="MTB Brnensko III"
    )
    olomouc = ForumThread.objects.create(url="https://bikeforum.example/olomouc", title="Olomoucko")
    published_route(brno, "brno-a", 16.6, 8000, 1)
    published_route(brno, "brno-b", 16.62, 31000, 2)
    published_route(olomouc, "olomouc-a", 17.25, 42000, 3)
    return {"brno": brno, "olomouc": olomouc}


def test_routes_group_by_thread_with_counts_and_a_lone_route(
    threads: dict[str, ForumThread],
) -> None:
    response = Client().get("/api/v1/routes/threads/")
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 2
    assert payload["route_count"] == 3
    groups = {group["thread"]["title"]: group for group in payload["results"]}
    brno = groups["MTB Brnensko III"]
    assert brno["route_count"] == 2
    assert (Decimal(brno["min_distance_m"]), Decimal(brno["max_distance_m"])) == (
        Decimal(8000),
        Decimal(31000),
    )
    assert brno["route"] is None
    assert brno["thread"]["id"] == threads["brno"].pk
    lone = groups["Olomoucko"]
    assert lone["route_count"] == 1
    assert lone["route"]["title"] == "olomouc-a"


def test_thread_groups_follow_the_route_filters(threads: dict[str, ForumThread]) -> None:
    payload = Client().get("/api/v1/routes/threads/?min_distance_m=10000").json()
    counts = {group["thread"]["title"]: group["route_count"] for group in payload["results"]}
    assert counts == {"MTB Brnensko III": 1, "Olomoucko": 1}


def test_route_list_filters_one_thread(threads: dict[str, ForumThread]) -> None:
    payload = Client().get(f"/api/v1/routes/?thread={threads['brno'].pk}").json()
    assert sorted(route["title"] for route in payload["results"]) == ["brno-a", "brno-b"]
    assert Client().get("/api/v1/routes/?thread=abc").status_code == 400


def test_near_must_be_a_point() -> None:
    assert Client().get("/api/v1/routes/?near=16.6").status_code == 400
    assert Client().get("/api/v1/routes/threads/?near=200,10").status_code == 400


@pytest.mark.skipif(connection.vendor != "postgresql", reason="distance needs PostGIS")
def test_near_puts_the_closest_routes_and_threads_first(threads: dict[str, ForumThread]) -> None:
    routes = Client().get("/api/v1/routes/?near=17.3,49.2").json()["results"]
    assert routes[0]["title"] == "olomouc-a"
    groups = Client().get("/api/v1/routes/threads/?near=17.3,49.2").json()["results"]
    assert [group["thread"]["title"] for group in groups] == ["Olomoucko", "MTB Brnensko III"]
    assert len(groups[0]["bounds"]) == 4
    groups = Client().get("/api/v1/routes/threads/?near=16.6,49.2").json()["results"]
    assert groups[0]["thread"]["title"] == "MTB Brnensko III"
