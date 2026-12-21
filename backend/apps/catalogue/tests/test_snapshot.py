import gzip
import json
import stat
import struct
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.contrib.gis.geos import GEOSGeometry
from django.core.management import call_command
from django.db import connection
from pmtiles.reader import MmapSource, Reader

from apps.catalogue import snapshot
from apps.catalogue.models import (
    ForumPost,
    ForumThread,
    ProcessingStatus,
    Route,
    RouteBrowseGeometry,
    RouteLifecycle,
)
from apps.catalogue.services import approve_version, record_route_version, register_source

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.skipif(connection.vendor != "postgresql", reason="the snapshot needs PostGIS"),
]


def _route(key: str, coordinates: list[list[float]], ascent: str | None = None) -> Route:
    thread = ForumThread.objects.create(url=f"https://example.test/{key}", title=key)
    post = ForumPost.objects.create(thread=thread, url=f"https://example.test/{key}#1")
    route = Route.objects.create(display_title=key)
    source, _ = register_source(route=route, post=post, mapy_url=f"https://mapy.com/s/{key}")
    version, _ = record_route_version(
        source=source,
        checksum=key,
        normalized_geometry={"type": "LineString", "coordinates": coordinates},
        simplified_geometry={"type": "LineString", "coordinates": coordinates},
        technical_status=ProcessingStatus.VALID,
        distance_m=Decimal("20000"),
        ascent_m=Decimal(ascent) if ascent else None,
    )
    approve_version(version)
    return Route.objects.get(pk=route.pk)


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def _fields(data: bytes) -> list[tuple[int, Any]]:
    """Top-level protobuf fields: varints as ints, length-delimited as bytes."""

    fields: list[tuple[int, Any]] = []
    at = 0
    while at < len(data):
        key, at = _varint(data, at)
        number, wire = key >> 3, key & 7
        value: int | bytes
        if wire == 0:
            value, at = _varint(data, at)
        elif wire == 2:
            length, at = _varint(data, at)
            value, at = data[at : at + length], at + length
        else:  # pragma: no cover - MVT uses only these two here
            raise AssertionError(f"wire type {wire}")
        fields.append((number, value))
    return fields


def _packed(data: bytes) -> list[int]:
    numbers, at = [], 0
    while at < len(data):
        number, at = _varint(data, at)
        numbers.append(number)
    return numbers


def _features(tile: bytes) -> dict[int, dict[str, float]]:
    """Feature id to properties, of the routes layer in a gzipped vector tile."""

    features = {}
    for number, layer in _fields(gzip.decompress(tile)):
        assert number == 3
        layer_fields = _fields(layer)
        assert (1, b"routes") in layer_fields
        keys = [value.decode() for field, value in layer_fields if field == 3]
        # Every value here is a double: a Value message holding field 3 (64-bit).
        values = [struct.unpack("<d", value[1:9])[0] for field, value in layer_fields if field == 4]
        for feature_number, feature in layer_fields:
            if feature_number == 2:
                feature_fields = dict(_fields(feature))
                assert feature_fields[3] == 2  # a line
                tags = _packed(feature_fields.get(2, b""))
                features[feature_fields[1]] = {
                    keys[tags[at]]: values[tags[at + 1]] for at in range(0, len(tags), 2)
                }
    return features


def _feature_ids(tile: bytes) -> list[int]:
    return sorted(_features(tile))


def _tile(root: Path, zoom: int, x: int, y: int) -> bytes | None:
    current = json.loads((root / "current.json").read_text())
    with (root / current["tiles"]).open("rb") as handle:
        reader = Reader(MmapSource(handle))
        header = reader.header()
        assert header["clustered"]
        tile: bytes | None = reader.get(zoom, x, y)
        return tile


def _ids(root: Path) -> list[str]:
    current = json.loads((root / "current.json").read_text())
    return list(json.loads((root / current["ids"]).read_text()))


# Both lines lie in tile (5, 17, 10); Brno's start in (14, 8947, 5613).
BRNO = [[16.60, 49.19], [16.61, 49.195], [16.62, 49.2]]
PRAGUE = [[14.42, 50.08], [14.43, 50.085]]


def test_snapshot_holds_every_public_line_with_its_route_index(tmp_path: Path) -> None:
    brno = _route("brno", BRNO, ascent="310.5")
    prague = _route("prague", PRAGUE)
    hidden = _route("hidden", BRNO)
    Route.objects.filter(pk=hidden.pk).update(
        lifecycle=RouteLifecycle.QUARANTINED, quarantine_reason="test"
    )

    result = snapshot.build_route_snapshot(root=tmp_path)

    assert result.built and result.routes == 2
    ids = _ids(tmp_path)
    assert sorted(ids) == sorted([str(brno.pk), str(prague.pk)])
    # A feature's id is its route's place in ids.json, counted from 1.
    # (Lines shorter than a tile's pixel drop out: these few kilometres by zoom 2.)
    z5 = _tile(tmp_path, 5, 17, 10)
    assert z5 is not None and sorted(_feature_ids(z5)) == [1, 2]
    z14 = _tile(tmp_path, 14, 8947, 5613)
    assert z14 is not None
    assert [ids[index - 1] for index in _feature_ids(z14)] == [str(brno.pk)]
    # Distance and ascent, for the map's own range filters; none where unknown.
    assert _features(z14) == {ids.index(str(brno.pk)) + 1: {"d": 20000.0, "a": 310.5}}
    prague_id = ids.index(str(prague.pk)) + 1
    assert _features(z5)[prague_id] == {"d": 20000.0}
    assert _tile(tmp_path, 14, 0, 0) is None
    current = json.loads((tmp_path / "current.json").read_text())
    assert current["routes"] == 2 and current["max_zoom"] == 14
    assert current["tiles"] == f"v/{result.version}/routes.pmtiles"


def test_tiles_take_the_browse_line_of_their_zoom_like_the_viewport_api(
    tmp_path: Path,
) -> None:
    """Below the lowest browse zoom (and without browse lines) the simplified line."""

    route = _route("moved", BRNO)
    assert route.current_approved_version is not None
    # One browse line, elsewhere, tells which line a tile took.
    RouteBrowseGeometry.objects.filter(version=route.current_approved_version).delete()
    RouteBrowseGeometry.objects.create(
        version=route.current_approved_version,
        zoom=10,
        geometry=GEOSGeometry(json.dumps({"type": "LineString", "coordinates": PRAGUE})),
        tolerance_m=Decimal("1"),
    )

    snapshot.build_route_snapshot(root=tmp_path)

    # z5 serves browse zoom 6: none stored, so the simplified line (Brno).
    z5 = _tile(tmp_path, 5, 17, 10)
    assert z5 is not None and _feature_ids(z5) == [1]
    # z10 and closer serve the z10 line (Prague), not the simplified one.
    assert _tile(tmp_path, 10, 559, 350) is None
    z10 = _tile(tmp_path, 10, 553, 346)
    assert z10 is not None and _feature_ids(z10) == [1]
    z14 = _tile(tmp_path, 14, 8947, 5613)
    assert z14 is None
    # The header box is that of the closest lines, for clients that clip to it.
    current = json.loads((tmp_path / "current.json").read_text())
    with (tmp_path / current["tiles"]).open("rb") as handle:
        header = Reader(MmapSource(handle)).header()
    assert abs(header["min_lon_e7"] - 144_200_000) <= 1
    assert abs(header["max_lon_e7"] - 144_300_000) <= 1
    # Readable by nginx, which runs as another user.
    version_dir = tmp_path / "v" / current["version"]
    assert stat.S_IMODE(version_dir.stat().st_mode) == 0o755
    for path in (*version_dir.iterdir(), tmp_path / "current.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644, path


def test_a_damaged_current_version_is_rebuilt(tmp_path: Path) -> None:
    _route("brno", BRNO)
    first = snapshot.build_route_snapshot(root=tmp_path)
    (tmp_path / "v" / first.version / "ids.json").write_bytes(b"")

    again = snapshot.build_route_snapshot(root=tmp_path)

    assert again.built and again.version == first.version
    assert _ids(tmp_path) != []


def test_unchanged_catalogue_keeps_the_snapshot_and_a_change_makes_a_new_one(
    tmp_path: Path,
) -> None:
    route = _route("brno", BRNO)
    first = snapshot.build_route_snapshot(root=tmp_path)

    again = snapshot.build_route_snapshot(root=tmp_path)
    assert not again.built and again.version == first.version
    # The same catalogue makes the same bytes, so a forced build changes no URL.
    forced = snapshot.build_route_snapshot(root=tmp_path, force=True)
    assert forced.built and forced.version == first.version

    Route.objects.filter(pk=route.pk).update(
        lifecycle=RouteLifecycle.QUARANTINED, quarantine_reason="test"
    )
    emptied = snapshot.build_route_snapshot(root=tmp_path)
    assert emptied.built and emptied.version != first.version and emptied.routes == 0
    assert _ids(tmp_path) == []


def test_old_versions_are_pruned_but_never_the_current_one(tmp_path: Path, settings: Any) -> None:
    settings.ROUTE_SNAPSHOT_KEEP = 2
    versions = []
    for key, coordinates in (("a", BRNO), ("b", PRAGUE), ("c", [[17.0, 49.5], [17.1, 49.6]])):
        _route(key, coordinates)
        versions.append(snapshot.build_route_snapshot(root=tmp_path).version)
    (tmp_path / ".build-left-over").mkdir()

    _route("d", [[15.0, 50.5], [15.1, 50.6]])
    versions.append(snapshot.build_route_snapshot(root=tmp_path).version)

    kept = sorted(path.name for path in (tmp_path / "v").iterdir())
    assert kept == sorted(versions[-2:])
    assert not list(tmp_path.glob(".build-*"))


def test_a_build_in_progress_is_not_started_twice(tmp_path: Path) -> None:
    _route("brno", BRNO)
    with snapshot._lock(tmp_path) as locked:
        assert locked
        result = snapshot.build_route_snapshot(root=tmp_path)
    assert not result.built
    assert not (tmp_path / "current.json").exists()


def test_command_and_periodic_task_build_into_the_configured_directory(settings: Any) -> None:
    _route("brno", BRNO)
    root = Path(settings.ROUTE_SNAPSHOT_DIR)

    call_command("build_route_snapshot")
    assert (root / "current.json").is_file()

    from apps.catalogue.tasks import build_route_snapshot_task

    assert build_route_snapshot_task.apply().result["built"] is False
