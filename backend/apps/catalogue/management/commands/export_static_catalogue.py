from collections.abc import Iterator
from pathlib import Path
from typing import Any

from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from apps.catalogue.models import ForumThread, Route, RouteVersion
from apps.catalogue.snapshot import build_route_snapshot
from apps.catalogue.spatial import _geojson
from apps.catalogue.static_catalogue import (
    LINE_PRECISION,
    LINE_TOLERANCE,
    CatalogueRoute,
    write_catalogue,
)


def _lines(version_ids: list[int]) -> dict[int, str]:
    table = connection.ops.quote_name(RouteVersion._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT id, ST_AsEncodedPolyline(ST_Simplify(
                ST_GeometryN(ST_LineMerge(normalized_geometry), 1), %s, true), %s)
            FROM {table} WHERE id = ANY(%s) AND normalized_geometry IS NOT NULL
            """,
            [LINE_TOLERANCE, LINE_PRECISION, version_ids],
        )
        return {version_id: line or "" for version_id, line in cursor.fetchall()}


def _gpx(route: Route) -> bytes | None:
    version = route.current_approved_version
    key = version.original_gpx_storage_key if version is not None else ""
    if not key or not default_storage.exists(key):
        return None
    with default_storage.open(key, "rb") as handle:
        return bytes(handle.read())


def catalogue_routes() -> Iterator[CatalogueRoute]:
    """Every public route, rendered by the serializers the API uses."""

    # The API app imports the catalogue, so the catalogue imports it only here.
    from apps.api.serializers import RouteSerializer, RouteSummarySerializer
    from apps.api.views_routes import _primary_threads, public_route_queryset

    # The list's own order, so an index is stable while nothing changes.
    queryset = public_route_queryset(detail=True, geometry=True).order_by("-updated_at", "id")
    pairs = list(queryset.values_list("pk", "current_approved_version_id"))
    lines = _lines([version_id for _, version_id in pairs])
    thread_ids = _primary_threads([pk for pk, _ in pairs])
    threads = ForumThread.objects.in_bulk(set(thread_ids.values()))
    for route in queryset.iterator(chunk_size=100):
        version = route.current_approved_version
        thread = threads.get(thread_ids.get(route.pk, 0))
        yield CatalogueRoute(
            summary=dict(RouteSummarySerializer(route).data),
            detail=dict(RouteSerializer(route).data),
            geometry=_geojson(version.normalized_geometry) if version else None,
            thread=(thread.pk, thread.title, thread.url) if thread else None,
            line=lines.get(version.pk, "") if version else "",
            gpx=_gpx(route),
        )


class Command(BaseCommand):
    help = "Write the public catalogue as static files (index, route details, GPX, map)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("out", type=Path, help="Directory to write (and clean up).")

    def handle(self, *args: Any, **options: Any) -> None:
        if connection.vendor != "postgresql":
            raise CommandError("the static catalogue needs PostGIS")
        out: Path = options["out"]
        # The command deletes what it does not know; never in a directory it did not make.
        # (A first run that died leaves its own files without current.json.)
        ours = {"snapshot", "index", "r", "gpx", "pages.json"}
        strangers = {path.name for path in out.iterdir()} - ours if out.exists() else set()
        if strangers and not (out / "current.json").is_file():
            raise CommandError(f"{out} is not empty and holds no catalogue")
        out.mkdir(parents=True, exist_ok=True)
        # Only the current version: an older one still draws the routes removed since.
        build_route_snapshot(root=out / "snapshot", keep=1)
        result = write_catalogue(out, catalogue_routes())
        self.stdout.write(
            f"{result.version}: {result.routes} routes, {result.gpx} with GPX, "
            f"index {result.index_bytes} bytes, "
            f"{result.written} files written, {result.deleted} deleted"
        )
