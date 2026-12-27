"""A static snapshot of the public route lines: vector tiles in one PMTiles file.

The browser draws the unfiltered map from this file (served by nginx, cached by
Cloudflare) instead of asking the viewport API at every pan. Filtered views, an
open thread and everything but the map's lines still use the API.

Layout of ``ROUTE_SNAPSHOT_DIR``::

    current.json             what to load now; short-lived in caches
    v/<version>/routes.pmtiles
    v/<version>/ids.json     route ids; a tile feature's id is its index + 1

A version directory never changes after it is written; caches keep its files
for a day, so a removed route leaves them within the removal policy's 24 hours.
``current.json`` names the newest one; the few versions before it stay for
browsers that loaded an older ``current.json``.

Tiny lines drop out of low-zoom tiles: a route shorter than a pixel at a zoom
(about 400 m at zoom 7) is missing there, where the viewport API draws a dot.
"""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

from .models import Route, RouteBrowseGeometry, RouteLifecycle, RouteVersion
from .spatial import browse_zooms

logger = logging.getLogger(__name__)

# Raise when the tiles change for the same catalogue (layer, encoding, zooms), so
# the next run rebuilds even though no route changed.
SNAPSHOT_FORMAT = 1
LAYER = "routes"
EXTENT = 4096
# Pixels (of EXTENT) drawn past a tile's edge, so line joins meet across tiles.
BUFFER = 64
CURRENT = "current.json"
VERSIONS = "v"
TILES = "routes.pmtiles"
IDS = "ids.json"
_WORLD = 20037508.342789244


@dataclass(frozen=True)
class SnapshotResult:
    built: bool
    version: str
    routes: int = 0
    tiles: int = 0
    size: int = 0


def snapshot_dir() -> Path:
    return Path(settings.ROUTE_SNAPSHOT_DIR)


def max_zoom() -> int:
    """The highest tile zoom; maps draw closer views from these tiles (overzoom)."""

    return min(max(int(settings.ROUTE_SNAPSHOT_MAX_ZOOM), 0), 16)


def _public_routes() -> list[tuple[str, int, Any]]:
    """Public routes by id, with the version whose line the map draws.

    The same set and order as the viewport API's candidates.
    """

    rows = (
        Route.objects.filter(
            lifecycle=RouteLifecycle.PUBLISHED, current_approved_version__isnull=False
        )
        .order_by("pk")
        .annotate(_lines_at=Max("current_approved_version__browse_geometries__generated_at"))
        .values_list("pk", "current_approved_version_id", "_lines_at")
    )
    return [(str(pk), int(version_id), lines_at) for pk, version_id, lines_at in rows]


def catalogue_fingerprint(routes: list[tuple[str, int, Any]]) -> str:
    """Changes whenever a public route, its approved version or its lines change."""

    digest = hashlib.sha256()
    digest.update(
        json.dumps(
            [SNAPSHOT_FORMAT, max_zoom(), sorted(browse_zooms())], separators=(",", ":")
        ).encode()
    )
    for route_id, version_id, lines_at in routes:
        stamp = lines_at.isoformat() if lines_at else ""
        digest.update(f"\n{route_id} {version_id} {stamp}".encode())
    return digest.hexdigest()


def _browse_zoom(zoom: int) -> int:
    """The stored line zoom the viewport API serves at map zoom ``zoom``."""

    return max(zoom, min(browse_zooms()))


def _tile_sql() -> str:
    browse = connection.ops.quote_name(RouteBrowseGeometry._meta.db_table)
    version = connection.ops.quote_name(RouteVersion._meta.db_table)
    # Each line takes the closest stored zoom at or below the tile's (else the
    # version's full line), as the viewport API does. A tile gets every line
    # that crosses it or its buffer.
    return f"""
WITH public_routes(i, version_id) AS (
    SELECT * FROM unnest(%(ids)s::integer[], %(versions)s::bigint[])
),
lines AS (
    SELECT public_routes.i, version.distance_m, version.ascent_m, ST_Transform(COALESCE(
        (SELECT browse.geometry FROM {browse} browse
          WHERE browse.version_id = public_routes.version_id
            AND browse.zoom = ANY(%(browse_zooms)s) AND browse.zoom <= %(browse_zoom)s
          ORDER BY browse.zoom DESC LIMIT 1),
        version.normalized_geometry), 3857) AS geom
    FROM public_routes JOIN {version} version ON version.id = public_routes.version_id
),
-- Short pieces keep each piece's tile range tight: a long line's own box would
-- cover thousands of tiles it never crosses.
pieces AS (
    SELECT lines.i, ST_Expand(piece, %(margin)s) AS box
    FROM lines CROSS JOIN LATERAL ST_Subdivide(lines.geom, 32) AS piece
    WHERE lines.geom IS NOT NULL AND NOT ST_IsEmpty(lines.geom)
),
crossed AS (
    SELECT DISTINCT pieces.i, x, y
    FROM pieces
    CROSS JOIN LATERAL generate_series(
        greatest(0, floor((ST_XMin(pieces.box) + {_WORLD}) / %(size)s)::integer),
        least(%(last)s, floor((ST_XMax(pieces.box) + {_WORLD}) / %(size)s)::integer)) AS x
    CROSS JOIN LATERAL generate_series(
        greatest(0, floor(({_WORLD} - ST_YMax(pieces.box)) / %(size)s)::integer),
        least(%(last)s, floor(({_WORLD} - ST_YMin(pieces.box)) / %(size)s)::integer)) AS y
),
-- NULL where the line only passes the tile's corner box, not the tile and buffer.
features AS (
    SELECT crossed.x, crossed.y, crossed.i, lines.distance_m, lines.ascent_m,
        ST_AsMVTGeom(lines.geom, ST_TileEnvelope(%(zoom)s, crossed.x, crossed.y),
            {EXTENT}, {BUFFER}, true) AS geom
    FROM crossed JOIN lines ON lines.i = crossed.i
)
SELECT tile.x, tile.y, ST_AsMVT(feature, %(layer)s, {EXTENT}, 'geom', 'i' ORDER BY feature.i)
FROM features tile
-- d and a (metres) let the map apply the distance and ascent filters itself; a
-- route without one has no such property, as the API leaves it out of any range.
CROSS JOIN LATERAL (
    SELECT tile.i AS i, tile.distance_m::float8 AS d, tile.ascent_m::float8 AS a,
        tile.geom AS geom
) feature
WHERE tile.geom IS NOT NULL
GROUP BY tile.x, tile.y
"""


def _tiles(versions: list[int], zoom: int) -> Iterator[tuple[int, bytes]]:
    """(tile id, gzipped MVT) of every tile at ``zoom`` that a route line crosses."""

    size = 2 * _WORLD / 2**zoom
    params = {
        "ids": list(range(1, len(versions) + 1)),
        "versions": versions,
        "browse_zooms": sorted(browse_zooms()),
        "browse_zoom": _browse_zoom(zoom),
        "margin": size * BUFFER / EXTENT,
        "size": size,
        "last": 2**zoom - 1,
        "zoom": zoom,
        "layer": LAYER,
    }
    with transaction.atomic(), connection.cursor() as cursor:
        # JIT compiling took longer (~0.4 s a query) than most of these queries.
        cursor.execute("SET LOCAL jit = off")
        cursor.execute(_tile_sql(), params)
        rows = [(zxy_to_tileid(zoom, x, y), bytes(data)) for x, y, data in cursor.fetchall()]
    for tile_id, data in sorted(rows):
        if data:
            yield tile_id, gzip.compress(data, compresslevel=9, mtime=0)


def _bounds(versions: list[int]) -> tuple[float, float, float, float]:
    """Longitude/latitude box of the lines the closest tiles draw."""

    browse = connection.ops.quote_name(RouteBrowseGeometry._meta.db_table)
    version = connection.ops.quote_name(RouteVersion._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM (
                SELECT ST_Extent(ST_Transform(COALESCE(
                    (SELECT browse.geometry FROM {browse} browse
                      WHERE browse.version_id = version.id
                        AND browse.zoom = ANY(%(browse_zooms)s)
                        AND browse.zoom <= %(browse_zoom)s
                      ORDER BY browse.zoom DESC LIMIT 1),
                    version.normalized_geometry), 4326)) AS e
                FROM {version} version WHERE version.id = ANY(%(versions)s::bigint[])
            ) extent
            """,
            {
                "versions": versions,
                "browse_zooms": sorted(browse_zooms()),
                "browse_zoom": _browse_zoom(max_zoom()),
            },
        )
        row = cursor.fetchone()
    if not row or row[0] is None:
        return (-180.0, -85.0, 180.0, 85.0)
    return (float(row[0]), float(row[1]), float(row[2]), float(row[3]))


def _write_pmtiles(path: Path, versions: list[int], fingerprint: str) -> int:
    """Write the tiles of every zoom; returns how many tiles hold lines."""

    count = 0
    west, south, east, north = _bounds(versions)
    with path.open("wb") as handle:
        writer = Writer(handle)
        # Zoom by zoom, each in tile-id order: the file comes out clustered.
        for zoom in range(max_zoom() + 1):
            for tile_id, data in _tiles(versions, zoom):
                writer.write_tile(tile_id, data)
                count += 1
        writer.finalize(
            {
                "tile_type": TileType.MVT,
                "tile_compression": Compression.GZIP,
                "min_lon_e7": int(west * 10_000_000),
                "min_lat_e7": int(south * 10_000_000),
                "max_lon_e7": int(east * 10_000_000),
                "max_lat_e7": int(north * 10_000_000),
                "center_zoom": 7,
                "center_lon_e7": int((west + east) / 2 * 10_000_000),
                "center_lat_e7": int((south + north) / 2 * 10_000_000),
            },
            {
                "name": "BikeMapy routes",
                "attribution": "BikeMapy",
                "vector_layers": [
                    {
                        "id": LAYER,
                        "fields": {"d": "Number", "a": "Number"},
                        "minzoom": 0,
                        "maxzoom": max_zoom(),
                    }
                ],
                "bikemapy": {"format": SNAPSHOT_FORMAT, "fingerprint": fingerprint},
            },
        )
    return count


def read_current(root: Path | None = None) -> dict[str, Any] | None:
    try:
        value = json.loads(((root or snapshot_dir()) / CURRENT).read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _file_digest(*paths: Path) -> str:
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    return digest.hexdigest()[:16]


def _fsync(path: Path) -> None:
    """Flush a file or directory to disk, so a crash can't leave current.json
    naming files that were never written."""

    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_atomically(path: Path, content: bytes) -> None:
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    _fsync(path.parent)


def _prune(root: Path, keep: int, current: str) -> None:
    """Keep the current version and the ``keep`` - 1 newest others."""

    versions_dir = root / VERSIONS
    if not versions_dir.is_dir():
        return
    versions = sorted(
        (path for path in versions_dir.iterdir() if path.is_dir()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in [path for path in versions if path.name != current][keep - 1 :]:
        shutil.rmtree(path, ignore_errors=True)
    # Leftovers of a build that died half-way.
    for path in root.glob(".build-*"):
        shutil.rmtree(path, ignore_errors=True)


def _complete(version_dir: Path) -> bool:
    """Both files of a version are there and not empty."""

    try:
        return all((version_dir / name).stat().st_size > 0 for name in (TILES, IDS))
    except OSError:
        return False


@contextmanager
def _lock(root: Path) -> Iterator[bool]:
    with (root / ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def build_route_snapshot(
    *, force: bool = False, root: Path | None = None, keep: int | None = None
) -> SnapshotResult:
    """Write a new snapshot when the public routes changed since the current one.

    Cheap when nothing changed: one query over the public routes. Needs PostGIS.
    """

    if connection.vendor != "postgresql":
        raise RuntimeError("the route snapshot needs PostGIS")
    root = root or snapshot_dir()
    root.mkdir(parents=True, exist_ok=True)
    with _lock(root) as locked:
        if not locked:
            running = read_current(root) or {}
            return SnapshotResult(built=False, version=str(running.get("version", "")))
        routes = _public_routes()
        fingerprint = catalogue_fingerprint(routes)
        current = read_current(root)
        if (
            not force
            and current
            and current.get("fingerprint") == fingerprint
            and _complete(root / VERSIONS / str(current.get("version")))
        ):
            return SnapshotResult(built=False, version=str(current["version"]))
        build = Path(tempfile.mkdtemp(dir=root, prefix=".build-"))
        try:
            tiles_path = build / TILES
            ids_path = build / IDS
            tile_count = _write_pmtiles(
                tiles_path, [version for _, version, _ in routes], fingerprint
            )
            ids_path.write_bytes(
                json.dumps([route_id for route_id, _, _ in routes], separators=(",", ":")).encode()
            )
            version = _file_digest(tiles_path, ids_path)
            size = tiles_path.stat().st_size
            target = root / VERSIONS / version
            target.parent.mkdir(exist_ok=True)
            for path in (tiles_path, ids_path):
                os.chmod(path, 0o644)
                _fsync(path)
            if _complete(target):
                # The same tiles again (e.g. --force): keep the files caches have.
                os.utime(target)
            else:
                # A damaged copy of this version (a crash, a full disk) goes.
                shutil.rmtree(target, ignore_errors=True)
                os.chmod(build, 0o755)
                build.rename(target)
                _fsync(target.parent)
        finally:
            shutil.rmtree(build, ignore_errors=True)
        _write_atomically(
            root / CURRENT,
            json.dumps(
                {
                    "version": version,
                    "tiles": f"{VERSIONS}/{version}/{TILES}",
                    "ids": f"{VERSIONS}/{version}/{IDS}",
                    "routes": len(routes),
                    "max_zoom": max_zoom(),
                    "fingerprint": fingerprint,
                    "built_at": timezone.now().isoformat(),
                },
                separators=(",", ":"),
            ).encode(),
        )
        _prune(root, max(int(settings.ROUTE_SNAPSHOT_KEEP), 1) if keep is None else keep, version)
    logger.info(
        "route snapshot %s built: %d routes, %d tiles, %d bytes",
        version,
        len(routes),
        tile_count,
        size,
    )
    return SnapshotResult(
        built=True, version=version, routes=len(routes), tiles=tile_count, size=size
    )
