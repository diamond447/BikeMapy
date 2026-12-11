"""Compare the Django and Rust read APIs on the same viewports: same JSON, and how fast.

Run on the server, against nginx (Django) and the api-rs port::

    python3 scripts/compare_read_apis.py \\
        --django http://10.40.0.107:8080 --host bikemapy-api.example \\
        --rust http://127.0.0.1:8081

Every request carries a unique ``_cmp`` parameter that both APIs ignore, so
Django's response cache never answers and both sides do the full work. Keep
``--repeat`` small: Django throttles anonymous clients (``API_ANON_RATE``).
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
import urllib.error
import urllib.request
from itertools import count

VIEWPORTS = {
    "zoom 8, Czechia": "west=12.0&south=48.5&east=19.0&north=51.1&zoom=8",
    "zoom 10, Prague region": "west=13.9&south=49.7&east=15.1&north=50.4&zoom=10",
    "zoom 12, Brno": "west=16.45&south=49.12&east=16.75&north=49.28&zoom=12",
    "zoom 14, Prague centre": "west=14.38&south=50.06&east=14.46&north=50.10&zoom=14",
}
PATH = "/api/v1/routes/viewport/"
_unique = count()


def fetch(base: str, query: str, host: str | None) -> tuple[int, bytes, float]:
    url = f"{base.rstrip('/')}{PATH}?{query}&_cmp={time.time_ns()}-{next(_unique)}"
    # nginx is reached over plain HTTP; the tunnel normally says the client used HTTPS.
    headers = {"Host": host, "X-Forwarded-Proto": "https"} if host else {}
    request = urllib.request.Request(url, headers=headers)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body, status = response.read(), response.status
    except urllib.error.HTTPError as error:
        body, status = error.read(), error.code
    return status, body, (time.perf_counter() - started) * 1000


def summary(times: list[float]) -> str:
    ordered = sorted(times)
    p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    return f"median {statistics.median(ordered):6.0f} ms  p95 {p95:6.0f} ms"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--django", required=True, help="base URL serving Django (nginx)")
    parser.add_argument("--rust", required=True, help="base URL of api-rs")
    parser.add_argument("--host", help="Host header for the Django side (DJANGO_ALLOWED_HOSTS)")
    parser.add_argument("--repeat", type=int, default=10)
    args = parser.parse_args(argv)

    mismatches = 0
    for name, query in VIEWPORTS.items():
        django_status, django_body, _ = fetch(args.django, query, args.host)
        rust_status, rust_body, _ = fetch(args.rust, query, None)
        same = django_status == rust_status and json.loads(django_body) == json.loads(rust_body)
        mismatches += not same
        timings: dict[str, list[float]] = {"django": [], "rust": []}
        for _ in range(args.repeat):
            timings["django"].append(fetch(args.django, query, args.host)[2])
            timings["rust"].append(fetch(args.rust, query, None)[2])
        routes = len(json.loads(rust_body).get("routes", [])) if rust_status == 200 else 0
        print(
            f"{name}: {routes} routes, {len(rust_body) // 1024} kB, "
            f"{'same JSON' if same else f'DIFFERENT ({django_status} vs {rust_status})'}"
        )
        print(f"  django {summary(timings['django'])}")
        print(f"  rust   {summary(timings['rust'])}")
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(main())
