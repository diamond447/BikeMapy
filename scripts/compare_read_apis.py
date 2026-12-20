"""Compare the Django and Rust read APIs on the same requests: same answers, and how fast.

Run on the server before routing reads to api-rs, against the proxy (Django) and
the api-rs port; ``--env-file`` reads ``PUBLIC_HOST``, ``PROXY_BIND``,
``PROXY_PORT`` and ``API_RS_PORT`` from it::

    python3 scripts/compare_read_apis.py --env-file deploy/.env.production

or name them: ``--django http://10.40.0.107:8080 --host api.example
--rust http://127.0.0.1:8081``.

Covers the viewport (route lines and heatmap zooms, filters), the route list
(pages, search, filters, ``near``, errors), thread groups, the detail by id and
slug of several routes, the full geometry, GPX downloads, conditional requests,
CORS and the API root. Answers must be the same bytes with the same
``Content-Type``, ``Cache-Control``, ``ETag`` and CORS headers. A GPX download
from api-rs must hand Nginx ``/_protected_gpx/<storage key>``; with
``--media-root`` (the GPX volume's ``media`` directory) that file must hold the
bytes Django served. An api-rs ``501`` is a request it leaves to Django on
purpose: listed apart, not counted as different.
Requests carry the same Host and ``X-Forwarded-Proto`` to both sides, so the
absolute links match. Every pair shares a unique ``_cmp`` parameter that both
APIs ignore, so Django's response cache never answers and both do the full work.

Django throttles anonymous clients (``API_ANON_RATE``, 120/minute), so requests
to it are spaced by ``--pause``; keep ``--repeat`` small. Once the proxy routes
reads to api-rs (``X-BikeMapy-Upstream: api-rs``) there is nothing to compare,
and the script stops.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from itertools import count
from pathlib import Path
from typing import Any

VIEWPORT = "/api/v1/routes/viewport/"
BRNO = "west=16.45&south=49.12&east=16.75&north=49.28"
CZECHIA = "west=12.0&south=48.5&east=19.0&north=51.1"
ROUTES = "/api/v1/routes/"
THREADS = "/api/v1/routes/threads/"
REQUESTS = {
    "viewport zoom 6, heatmap": f"{VIEWPORT}?{CZECHIA}&zoom=6",
    "viewport zoom 8, Czechia": f"{VIEWPORT}?{CZECHIA}&zoom=8",
    "viewport zoom 10, Prague": f"{VIEWPORT}?west=13.9&south=49.7&east=15.1&north=50.4&zoom=10",
    "viewport zoom 12, Brno": f"{VIEWPORT}?{BRNO}&zoom=12",
    "viewport zoom 12, filtered": f"{VIEWPORT}?{BRNO}&zoom=12&search=okruh&min_distance=20",
    "viewport, bad bounds": f"{VIEWPORT}?west=20&south=49&east=10&north=50&zoom=10",
    "list, page 1": ROUTES,
    "list, page 5 of 50": f"{ROUTES}?page=5&page_size=50",
    "list, last page": f"{ROUTES}?page=last&page_size=50",
    "list, page past the end": f"{ROUTES}?page=99999",
    "list, search": f"{ROUTES}?search=brno",
    "list, near Brno": f"{ROUTES}?near=16.6,49.2",
    "list, filters": (
        f"{ROUTES}?min_distance=20&max_distance=80&min_ascent=200&loop_status=loop&year=2024"
    ),
    "list, category": f"{ROUTES}?category=mtb",
    "list, bad number": f"{ROUTES}?min_distance=abc",
    "threads": THREADS,
    "threads, near Prague, page 2": f"{THREADS}?near=14.42,50.08&page=2",
    "threads, filtered": f"{THREADS}?search=okruh&min_distance=30",
    "API root": "/api/v1/",
}
# Compared beside the bytes; Vary and Allow differ on purpose (api-rs/README.md).
HEADERS = ("Content-Type", "Cache-Control", "ETag", "Access-Control-Allow-Origin")
# The proxy turns Django's X-Accel-Redirect into the file; api-rs is asked directly.
GPX_HEADERS = ("Content-Type", "Content-Disposition")
PROTECTED = "/_protected_gpx/"
_unique = count()

Answer = tuple[int, bytes, Message, float]


class RoutedToRust(RuntimeError):
    pass


def fetch(
    base: str, path: str, host: str | None, token: str, extra: dict[str, str] | None = None
) -> Answer:
    separator = "&" if "?" in path else "?"
    url = f"{base.rstrip('/')}{path}{separator}_cmp={token}"
    # The proxy is reached over plain HTTP; the tunnel normally says the client used HTTPS.
    headers = {"X-Forwarded-Proto": "https", **({"Host": host} if host else {}), **(extra or {})}
    request = urllib.request.Request(url, headers=headers)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body, status, answer = response.read(), response.status, response.headers
    except urllib.error.HTTPError as error:
        body, status, answer = error.read(), error.code, error.headers
    return status, body, answer, (time.perf_counter() - started) * 1000


def summary(times: list[float]) -> str:
    ordered = sorted(times)
    p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    return f"median {statistics.median(ordered):6.0f} ms  p95 {p95:6.0f} ms"


def differences(
    path: str, django: Answer, rust: Answer, media_root: Path | None = None
) -> list[str]:
    """What differs between the two answers; empty when api-rs answers as Django."""

    if django[0] != rust[0]:
        return [f"status {django[0]} vs {rust[0]}"]
    if path.endswith("/gpx/") and django[0] == 200:
        found = [
            f"{name}: {django[2].get(name)!r} vs {rust[2].get(name)!r}"
            for name in GPX_HEADERS
            if django[2].get(name) != rust[2].get(name)
        ]
        location = rust[2].get("X-Accel-Redirect")
        if location is None:
            if rust[1] != django[1]:
                found.append("GPX bytes")
        elif not location.startswith(PROTECTED) or not django[1]:
            found.append(f"X-Accel-Redirect {location!r}")
        elif media_root is not None:
            stored = media_root / urllib.parse.unquote(location.removeprefix(PROTECTED))
            if not stored.is_file() or stored.read_bytes() != django[1]:
                found.append(f"stored GPX {stored} is not what Django served")
        return found
    found = [
        f"{name}: {django[2].get(name)!r} vs {rust[2].get(name)!r}"
        for name in HEADERS
        if django[2].get(name) != rust[2].get(name)
    ]
    if django[1] != rust[1]:
        at = next(
            (
                i
                for i, pair in enumerate(zip(django[1], rust[1], strict=False))
                if pair[0] != pair[1]
            ),
            min(len(django[1]), len(rust[1])),
        )
        window = slice(max(0, at - 60), at + 60)
        found.append(f"bytes at {at}: {django[1][window]!r} vs {rust[1][window]!r}")
    return found


def read_env_file(path: Path) -> dict[str, str]:
    """``NAME=value`` lines as Compose reads them (values unquoted, no expansion)."""

    settings = {}
    for line in path.read_text().splitlines():
        name, separator, value = line.partition("=")
        if separator and not name.lstrip().startswith("#"):
            settings[name.strip()] = value
    return settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--env-file", type=Path, help="deploy/.env.production, for the defaults")
    parser.add_argument("--django", help="base URL serving Django (the proxy)")
    parser.add_argument("--rust", help="base URL of api-rs")
    parser.add_argument("--host", help="Host header for both sides (DJANGO_ALLOWED_HOSTS)")
    parser.add_argument("--origin", help="an allowed CORS origin (CORS_ALLOWED_ORIGINS)")
    parser.add_argument("--media-root", type=Path, help="the GPX volume's media directory")
    parser.add_argument("--routes", type=int, default=3, help="routes whose detail to compare")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--pause", type=float, default=0.6, help="seconds after each Django call")
    args = parser.parse_args(argv)
    env = read_env_file(args.env_file) if args.env_file else {}
    django_base = args.django or (
        f"http://{env.get('PROXY_BIND') or '127.0.0.1'}:{env.get('PROXY_PORT') or '8080'}"
    )
    rust_base = args.rust or f"http://127.0.0.1:{env.get('API_RS_PORT') or '8081'}"
    host = args.host or env.get("PUBLIC_HOST") or None
    origin = args.origin or (env.get("CORS_ALLOWED_ORIGINS") or "").split(",")[0] or None

    def pair(
        path: str, extra: dict[str, str] | None = None, token: str | None = None
    ) -> tuple[Answer, Answer]:
        token = token or f"{time.time_ns()}-{next(_unique)}"
        django = fetch(django_base, path, host, token, extra)
        time.sleep(args.pause)
        if django[2].get("X-BikeMapy-Upstream") == "api-rs":
            raise RoutedToRust(path)
        return django, fetch(rust_base, path, host, token, extra)

    requests = dict(REQUESTS)
    try:
        _, first = pair(f"{ROUTES}?page_size={args.routes}")
        results: list[dict[str, Any]] = (
            json.loads(first[1]).get("results", []) if first[0] == 200 else []
        )
        for index, route in enumerate(results):
            route_id, slug = route["id"], urllib.parse.quote(route["slug"])
            requests |= {
                f"detail {index}": f"{ROUTES}{route_id}/",
                f"detail {index} with geometry": f"{ROUTES}{route_id}/?include=geometry",
                f"detail {index} by slug": f"{ROUTES}by-slug/{slug}/",
                f"geometry {index}": f"{ROUTES}{route_id}/geometry/",
                f"GPX download {index}": f"{ROUTES}{route_id}/gpx/",
            }
        requests["missing route"] = f"{ROUTES}00000000-0000-4000-8000-000000000000/"
        mismatches, left_to_django = 0, []
        checks: list[tuple[str, str, dict[str, str] | None]] = [
            (name, path, None) for name, path in requests.items()
        ]
        if origin:
            checks.append(("list, CORS origin", ROUTES, {"Origin": origin}))
        for name, path, extra in checks:
            django, rust = pair(path, extra)
            if rust[0] == 501:
                left_to_django.append(name)
                print(f"{name}: left to Django (501)")
                continue
            found = differences(path, django, rust, args.media_root)
            mismatches += bool(found)
            timings: dict[str, list[float]] = {"django": [], "rust": []}
            for _ in range(args.repeat):
                again_django, again_rust = pair(path, extra)
                timings["django"].append(again_django[3])
                timings["rust"].append(again_rust[3])
            verdict = "same" if not found else "DIFFERENT: " + "; ".join(found)
            print(f"{name}: {len(rust[1]) // 1024} kB, {verdict}")
            print(f"  django {summary(timings['django'])}")
            print(f"  rust   {summary(timings['rust'])}")
        # A conditional request answers 304 on both sides. It repeats the first
        # request's _cmp token: the list's links carry it, so the ETag depends on it.
        token = f"{time.time_ns()}-{next(_unique)}"
        django, _ = pair(ROUTES, token=token)
        if etag := django[2].get("ETag"):
            django, rust = pair(ROUTES, {"If-None-Match": etag}, token=token)
            found = [] if django[0] == rust[0] == 304 else [f"{django[0]} vs {rust[0]}"]
            mismatches += bool(found)
            print("list, If-None-Match: " + ("same" if not found else "DIFFERENT: " + found[0]))
    except RoutedToRust as routed:
        print(f"{routed}: the proxy already routes reads to api-rs; nothing to compare")
        return 2
    print(
        f"{len(checks) + 1} requests, {mismatches} different, {len(left_to_django)} left to Django"
    )
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(main())
