from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command

from apps.catalogue.management.commands import repair_catalogue
from apps.catalogue.models import (
    ForumAuthor,
    ForumPost,
    ForumThread,
    ProcessingStatus,
    Route,
    RouteLifecycle,
    RouteSource,
    RouteVersion,
)
from apps.catalogue.services import quarantine_route
from apps.ingestion.gpx import GpxExtractionError, extract_gpx, parse_gpx
from apps.ingestion.models import ExtractionAttempt

Point = tuple[float, float]
TISNOV: Point = (16.424, 49.349)
KURIM: Point = (16.531, 49.299)


def line(*stops: Point, steps: int = 20) -> list[Point]:
    points = [stops[0]]
    for a, b in zip(stops, stops[1:], strict=False):
        points += [
            (a[0] + (b[0] - a[0]) * i / steps, a[1] + (b[1] - a[1]) * i / steps)
            for i in range(1, steps + 1)
        ]
    return points


@pytest.mark.django_db
def test_repair_imports_wrong_routes_again(monkeypatch: pytest.MonkeyPatch) -> None:
    thread = ForumThread.objects.create(url="https://forum.test/t", title="Trips")
    post = ForumPost.objects.create(
        thread=thread,
        url="https://forum.test/t#1",
        author=ForumAuthor.objects.create(username="rider"),
        posted_at=datetime(2020, 4, 10, tzinfo=UTC),
    )

    def route(url: str, elevations: list[float]) -> Route:
        item = Route.objects.create(lifecycle=RouteLifecycle.PUBLISHED, thread_title="Trips")
        source = RouteSource.objects.create(route=item, mapy_url=url)
        source.posts.add(post)
        climb = max(elevations) - elevations[0]
        item.current_approved_version = RouteVersion.objects.create(
            source=source,
            version_number=1,
            checksum=url,
            technical_status=ProcessingStatus.VALID,
            normalized_geometry=_geometry(line(TISNOV, KURIM)),
            ascent_m=climb,
            descent_m=0,
            elevation_profile=[
                {"distance_m": index, "elevation_m": value}
                for index, value in enumerate(elevations)
            ],
        )
        item.save()
        return item

    flat = route("https://mapy.com/s/flat", [0, 0])
    hilly = route("https://mapy.com/s/hilly", [0, 90])
    hidden = route("https://mapy.com/s/hidden", [0, 90])
    quarantine_route(hidden, reason="High-confidence spatial duplicate; awaiting moderation.")
    out = StringIO()
    call_command("repair_catalogue", "--reimport-flat", stdout=out)

    flat.refresh_from_db()
    assert "2 routes; 1 have no elevations" in out.getvalue()
    attempt = ExtractionAttempt.objects.get()
    assert attempt.source.route == flat

    def shares_variant(url: str) -> bool:
        if url.endswith("flat"):
            raise GpxExtractionError("gone")
        return True

    monkeypatch.setattr(repair_catalogue, "shares_route_variant", shares_variant)
    call_command("repair_catalogue", "--reimport-variants", "--pause=0", stdout=out, stderr=out)
    assert "2 share an alternative (1 links not resolved); queued 2" in out.getvalue()
    assert {item.source.route for item in ExtractionAttempt.objects.exclude(pk=attempt.pk)} == {
        hilly,
        hidden,
    }

    # The new file has no elevations, so its version has no ascent either.
    result = extract_gpx(
        attempt.source_id, attempt_id=attempt.pk, adapter=lambda url: _gpx(line(TISNOV, KURIM))
    )
    assert result["created"] and result["published"]
    flat.refresh_from_db()
    assert flat.current_approved_version is not None
    assert flat.current_approved_version.ascent_m is None


@pytest.mark.parametrize("elevation", ["", "<ele>0.0</ele>"])
def test_a_file_without_elevations_has_no_ascent(elevation: str) -> None:
    parsed = parse_gpx(_gpx(line(TISNOV, KURIM), elevation))
    assert parsed.ascent_m is None and parsed.descent_m is None


def _gpx(points: list[Point], elevation: str = "") -> bytes:
    body = "".join(
        f'<trkpt lat="{latitude}" lon="{longitude}">{elevation}</trkpt>'
        for longitude, latitude in points
    )
    return (
        '<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><trkseg>{body}</trkseg></trk></gpx>"
    ).encode()


def _geometry(points: list[Point]) -> Any:
    from apps.catalogue.services import _prepare_geometry

    return _prepare_geometry({"type": "LineString", "coordinates": points})
