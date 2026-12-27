# mypy: disable-error-code="import-untyped"

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import CommandError, call_command
from django.db import connection
from rest_framework.test import APIClient

from apps.catalogue.models import (
    ForumPost,
    ForumThread,
    ProcessingStatus,
    Route,
    RouteLifecycle,
)
from apps.catalogue.services import approve_version, record_route_version, register_source

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(connection.vendor != "postgresql", reason="the export needs PostGIS"),
]


def _route(key: str, gpx: bytes | None = None) -> Route:
    thread = ForumThread.objects.create(url=f"https://example.test/{key}", title=f"Vlákno {key}")
    post = ForumPost.objects.create(thread=thread, url=f"https://example.test/{key}#1")
    route = Route.objects.create(display_title=key)
    source, _ = register_source(route=route, post=post, mapy_url=f"https://mapy.com/s/{key}")
    line = {"type": "LineString", "coordinates": [[15.0, 50.0], [15.1, 50.05], [15.2, 50.0]]}
    storage_key = default_storage.save(f"gpx/{key}.gpx", ContentFile(gpx)) if gpx else ""
    version, _ = record_route_version(
        source=source,
        checksum=key,
        normalized_geometry=line,
        technical_status=ProcessingStatus.VALID,
        distance_m=Decimal("20000"),
        storage_key=storage_key,
    )
    approve_version(version)
    return Route.objects.get(pk=route.pk)


def _load(out: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    current = json.loads((out / "current.json").read_text())
    return current, json.loads((out / current["index"]).read_text())


def test_export_holds_what_the_api_serves(tmp_path: Path, settings: Any) -> None:
    settings.MEDIA_ROOT = tmp_path / "media"
    route = _route("Šumava", gpx=b"<gpx/>")
    out = tmp_path / "out"

    call_command("export_static_catalogue", out)

    current, index = _load(out)
    assert current["routes"] == 1
    assert json.loads((out / "pages.json").read_text()) == [[str(route.pk), "Vlákno Šumava"]]
    [row] = index["routes"]
    assert row[:3] == [str(route.pk), route.slug, "Šumava"]
    assert index["threads"][row[11]][1:] == ["Vlákno Šumava", "https://example.test/Šumava"]
    assert row[14]  # a coarse line
    stored = json.loads((out / "r" / f"{route.pk}.{row[15]}.json").read_text())
    api = APIClient().get(f"/api/v1/routes/{route.pk}/").json()
    gpx = stored["route"].pop("gpx_download_url")
    assert (out / gpx).read_bytes() == b"<gpx/>"
    assert gpx.endswith(f"/{route.slug}.gpx")
    api.pop("gpx_download_url")
    assert stored["route"] == api
    geometry = APIClient().get(f"/api/v1/routes/{route.pk}/geometry/").json()
    assert stored["geometry"] == geometry["geometry"]


def test_rebuild_writes_only_changes_and_drops_removed_routes(tmp_path: Path) -> None:
    kept, removed = _route("kept"), _route("removed")
    out = tmp_path / "out"
    call_command("export_static_catalogue", out)
    before = {path: path.stat().st_mtime_ns for path in out.rglob("*") if path.is_file()}

    call_command("export_static_catalogue", out)
    assert before == {path: path.stat().st_mtime_ns for path in out.rglob("*") if path.is_file()}

    Route.objects.filter(pk=removed.pk).update(
        lifecycle=RouteLifecycle.QUARANTINED, quarantine_reason="test"
    )
    call_command("export_static_catalogue", out)
    # The old map still had the line of the removed route.
    assert len(list((out / "snapshot" / "v").iterdir())) == 1
    names = [path.name for path in out.rglob("*") if path.is_file()]
    assert not any(str(removed.pk) in name for name in names)
    assert any(str(kept.pk) in name for name in names)
    assert str(removed.pk) not in "".join(
        path.read_text() for path in out.rglob("*.json") if path.is_file()
    )


def test_continues_a_first_export_that_died(tmp_path: Path) -> None:
    (tmp_path / "snapshot").mkdir()
    call_command("export_static_catalogue", tmp_path)
    assert (tmp_path / "current.json").is_file()


def test_refuses_a_directory_that_is_not_a_catalogue(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("mine")
    with pytest.raises(CommandError):
        call_command("export_static_catalogue", tmp_path)
    assert (tmp_path / "keep.txt").exists()
