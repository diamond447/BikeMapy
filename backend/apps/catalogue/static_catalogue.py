"""The whole public catalogue as static files, for a site without a public backend.

Layout of the output directory (upload it to an object store or a CDN as is)::

    current.json                 what to load now
    pages.json                   id and name of every route, for the sitemap
    index/<version>.json         every public route: list fields and a coarse line
    r/<id>.<hash>.json           one route's detail and its full geometry
    gpx/<hash>/<slug>.gpx        the approved GPX file, named as visitors save it
    snapshot/                    the map's lines (apps.catalogue.snapshot), written before

``current.json`` and ``pages.json`` change in place. Every other name carries a hash of
its content, so the files can be cached for good, and a rebuild writes only what changed.
Files no public route needs any more are deleted; a sync that also deletes (``rclone
sync``) takes a removed route off the web with them.

The browser filters, groups and searches the index itself
(frontend/src/api/staticCatalogue.ts); nothing here answers queries.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

FORMAT = 1
CURRENT = "current.json"
PAGES = "pages.json"
# Degrees. The coarse line decides "in the map view" and "nearest", as the API does on
# its simplified line; about 350 m is enough for both.
LINE_TOLERANCE = 0.005
LINE_PRECISION = 3


@dataclass(frozen=True)
class CatalogueRoute:
    """One public route, in the shapes the API serves."""

    summary: dict[str, Any]
    detail: dict[str, Any]
    geometry: dict[str, Any] | None
    # id, title and URL of the forum thread the route is grouped under.
    thread: tuple[int, str, str] | None
    # Encoded polyline (latitude first, LINE_PRECISION digits) of the simplified line.
    line: str
    gpx: bytes | None = None


@dataclass
class ExportResult:
    version: str
    routes: int = 0
    gpx: int = 0
    written: int = 0
    deleted: int = 0
    index_bytes: int = 0


@dataclass
class _Table:
    """Values the rows refer to by position, each stored once."""

    values: list[Any] = field(default_factory=list)
    places: dict[str, int] = field(default_factory=dict)

    def add(self, value: Any) -> int:
        key = _dump(value).decode()
        if key not in self.places:
            self.places[key] = len(self.values)
            self.values.append(value)
        return self.places[key]


def _dump(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode()


def _hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:16]


def _write(path: Path, content: bytes) -> bool:
    """Write a content-named file; False when it is already there."""

    if path.is_file() and path.stat().st_size == len(content):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(content)
    temporary.replace(path)
    return True


def index_row(route: CatalogueRoute, threads: _Table, people: _Table, file: str) -> list[Any]:
    summary = route.summary
    sources = [
        [
            source["mapy_url"],
            source["title"],
            source["status"],
            source["last_checked_at"],
            source["last_successful_check_at"],
            [
                [
                    post["url"],
                    threads.add([None, post["thread_title"], post["thread_url"]])
                    if route.thread is None or post["thread_url"] != route.thread[2]
                    else threads.add(list(route.thread)),
                    people.add(post["author"]),
                    post["posted_at"],
                ]
                for post in source["posts"]
            ],
        ]
        for source in summary["sources"]
    ]
    return [
        str(summary["id"]),
        summary["slug"],
        summary["title"],
        summary["distance_m"],
        summary["ascent_m"],
        summary["descent_m"],
        summary["loop_status"],
        summary["source_status"],
        int(bool(summary["reviewed"])),
        summary["created_at"],
        summary["updated_at"],
        threads.add(list(route.thread)) if route.thread else -1,
        summary["categories"],
        sources,
        route.line,
        file,
    ]


def _replace(path: Path, content: bytes) -> bool:
    """Write a file that changes in place; False when it already says so."""

    if path.is_file() and path.read_bytes() == content:
        return False
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_bytes(content)
    temporary.replace(path)
    return True


def _page_name(summary: dict[str, Any]) -> str:
    """What the route's page is named after (routePageUrl in frontend/src/routePages.ts)."""

    posts = summary["sources"][0]["posts"] if summary["sources"] else []
    return str(posts[0]["thread_title"] if posts else summary["title"])


def write_catalogue(out: Path, routes: Iterable[CatalogueRoute]) -> ExportResult:
    """Write the files of ``routes`` and delete those no route needs any more."""

    threads, people = _Table(), _Table()
    rows: list[list[Any]] = []
    pages: list[list[str]] = []
    keep: set[Path] = set()
    result = ExportResult(version="")

    def write(name: str, content: bytes) -> None:
        path = out / name
        keep.add(path)
        result.written += _write(path, content)

    for route in routes:
        detail = dict(route.detail)
        detail["geometry"] = None
        detail["gpx_download_url"] = None
        if route.gpx is not None:
            gpx = f"gpx/{_hash(route.gpx)}/{route.summary['slug']}.gpx"
            write(gpx, route.gpx)
            detail["gpx_download_url"] = gpx
            result.gpx += 1
        content = _dump({"route": detail, "geometry": route.geometry})
        file = _hash(content)[:8]  # only tells apart versions of one route
        write(f"r/{route.summary['id']}.{file}.json", content)
        rows.append(index_row(route, threads, people, file))
        pages.append([str(route.summary["id"]), _page_name(route.summary)])

    index = _dump(
        {"format": FORMAT, "threads": threads.values, "people": people.values, "routes": rows}
    )
    result.version, result.routes, result.index_bytes = _hash(index), len(rows), len(index)
    write(f"index/{result.version}.json", index)
    result.written += _replace(out / PAGES, _dump(pages))
    # Last: a reader must never find a pointer to files that are not there yet.
    pointer = _dump(
        {
            "format": FORMAT,
            "version": result.version,
            "index": f"index/{result.version}.json",
            "routes": len(rows),
        }
    )
    result.written += _replace(out / CURRENT, pointer)

    for folder in ("index", "r", "gpx"):
        for path in sorted((out / folder).rglob("*"), reverse=True):
            if path.is_file() and path not in keep:
                path.unlink()
                result.deleted += 1
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
    return result
