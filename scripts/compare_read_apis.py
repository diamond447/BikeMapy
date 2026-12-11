"""Compare the Django and Rust read APIs on the same requests: same answers, and how fast.

Run on the server before routing reads to api-rs, against the proxy (Django) and
the api-rs port::

    python3 scripts/compare_read_apis.py \\
        --django http://10.40.0.107:8080 --host bikemapy-api.example \\
        --rust http://127.0.0.1:8081

Covers the viewport, the route list (pages, search, ``near``), thread groups,
the detail by id and slug, the full geometry, GPX downloads and the API root.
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
from typing import Any

VIEWPORT = "/api/v1/routes/viewport/"
BRNO = "west=16.45&south=49.12&east=16.75&north=49.28"
REQUESTS = {
    "viewport zoom 8, Czechia": f"{VIEWPORT}?west=12.0&south=48.5&east=19.0&north=51.1&zoom=8",
    "viewport zoom 10, Prague": f"{VIEWPORT}?west=13.9&south=49.7&east=15.1&north=50.4&zoom=10",
    "viewport zoom 12, Brno": f"{VIEWPORT}?{BRNO}&zoom=12",
    "viewport zoom 12, filtered": f"{VIEWPORT}?{BRNO}&zoom=12&search=okruh&min_distance=20",
    "list, page 1": "/api/v1/routes/",
    "list, page 5 of 50": "/api/v1/routes/?page=5&page_size=50",
    "list, search": "/api/v1/routes/?search=brno",
    "list, near Brno": "/api/v1/routes/?near=16.6,49.2",
    "threads": "/api/v1/routes/threads/",
    "threads, near Prague, page 2": "/api/v1/routes/threads/?near=14.42,50.08&page=2",
    "API root": "/api/v1/",
}
# The proxy turns Django's X-Accel-Redirect into the file; api-rs is asked directly.
GPX_HEADERS = ("Content-Type", "Content-Disposition")
_unique = count()

Answer = tuple[int, bytes, Message, float]


class RoutedToRust(RuntimeError):
    pass


def fetch(base: str, path: str, host: str | None, token: str) -> Answer:
    separator = "&" if "?" in path else "?"
    url = f"{base.rstrip('/')}{path}{separator}_cmp={token}"
    # The proxy is reached over plain HTTP; the tunnel normally says the client used HTTPS.
    headers = {"X-Forwarded-Proto": "https", **({"Host": host} if host else {})}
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


def same(path: str, django: Answer, rust: Answer) -> bool:
    if django[0] != rust[0]:
        return False
    if path.endswith("/gpx/") and django[0] == 200:
        return all(django[2].get(name) == rust[2].get(name) for name in GPX_HEADERS)
    try:
        return bool(json.loads(django[1]) == json.loads(rust[1]))
    except ValueError:
        return django[1] == rust[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--django", required=True, help="base URL serving Django (the proxy)")
    parser.add_argument("--rust", required=True, help="base URL of api-rs")
    parser.add_argument("--host", help="Host header for both sides (DJANGO_ALLOWED_HOSTS)")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--pause", type=float, default=0.6, help="seconds after each Django call")
    args = parser.parse_args(argv)

    def pair(path: str) -> tuple[Answer, Answer]:
        token = f"{time.time_ns()}-{next(_unique)}"
        django = fetch(args.django, path, args.host, token)
        time.sleep(args.pause)
        if django[2].get("X-BikeMapy-Upstream") == "api-rs":
            raise RoutedToRust(path)
        return django, fetch(args.rust, path, args.host, token)

    requests = dict(REQUESTS)
    try:
        _, first = pair("/api/v1/routes/?page_size=1")
        results: list[dict[str, Any]] = (
            json.loads(first[1]).get("results", []) if first[0] == 200 else []
        )
        if results:
            route_id, slug = results[0]["id"], urllib.parse.quote(results[0]["slug"])
            requests |= {
                "detail": f"/api/v1/routes/{route_id}/",
                "detail with geometry": f"/api/v1/routes/{route_id}/?include=geometry",
                "detail by slug": f"/api/v1/routes/by-slug/{slug}/",
                "geometry": f"/api/v1/routes/{route_id}/geometry/",
                "GPX download": f"/api/v1/routes/{route_id}/gpx/",
                "missing route": "/api/v1/routes/00000000-0000-4000-8000-000000000000/",
            }
        mismatches = 0
        for name, path in requests.items():
            django, rust = pair(path)
            matches = same(path, django, rust)
            mismatches += not matches
            timings: dict[str, list[float]] = {"django": [], "rust": []}
            for _ in range(args.repeat):
                again_django, again_rust = pair(path)
                timings["django"].append(again_django[3])
                timings["rust"].append(again_rust[3])
            verdict = "same" if matches else f"DIFFERENT ({django[0]} vs {rust[0]})"
            print(f"{name}: {len(rust[1]) // 1024} kB, {verdict}")
            print(f"  django {summary(timings['django'])}")
            print(f"  rust   {summary(timings['rust'])}")
    except RoutedToRust as routed:
        print(f"{routed}: the proxy already routes reads to api-rs; nothing to compare")
        return 2
    print(f"{len(requests)} requests, {mismatches} different")
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(main())
