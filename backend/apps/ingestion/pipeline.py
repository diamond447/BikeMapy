"""Progress of the whole pipeline: forum crawl, Mapy links, GPX import and the catalogue."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from django.db.models import Count, Sum
from django.utils import timezone

from apps.analytics.models import AnalyticsCounter, RouteEventCounter
from apps.catalogue.models import ProcessingStatus, Route, RouteLifecycle, RouteSource

from .models import CrawlCheckpoint, CrawlPageStatus, CrawlPageWork, CrawlTask, ExtractionAttempt

# Link kinds, in the order they are checked; the first match wins.
LINK_KINDS: list[tuple[str, str, re.Pattern[str]]] = [
    ("short", "Short link (/s/)", re.compile(r"/s/[A-Za-z0-9]+")),
    ("measure", "Distance measurement (rm=)", re.compile(r"mereni-vzdalenosti|[?&]rm=")),
    ("points", "Custom points (vlastni-body)", re.compile(r"vlastni-body")),
    ("planned", "Planned route (rc=)", re.compile(r"[?&]rc=")),
    ("saved", "Saved route (dim=)", re.compile(r"[?&]dim=")),
    ("legacy", "Old address (#!)", re.compile(r"#!")),
]
OTHER_KIND = ("other", "Other Mapy address")

_URL = re.compile(r"https?://\S+")
_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_HEX = re.compile(r"\b[0-9a-f]{12,}\b", re.IGNORECASE)
GROUP_EXAMPLES = 5
TOP_GROUPS = 20


def link_kind(url: str) -> tuple[str, str]:
    for key, label, pattern in LINK_KINDS:
        if pattern.search(url):
            return key, label
    return OTHER_KIND


def failure_reason(error: str) -> str:
    """One line per kind of failure: addresses, ids and numbers are blanked out."""

    line = next((part.strip() for part in error.splitlines() if part.strip()), "")
    if not line:
        return "(no error recorded)"
    line = _URL.sub("<url>", line)
    line = _HEX.sub("<id>", line)
    line = _NUMBER.sub("N", line)
    return line[:160]


def reason_key(reason: str) -> str:
    """A short, URL-safe key for a failure reason, used by the requeue button."""

    return hashlib.sha256(reason.encode()).hexdigest()[:16]


@dataclass
class FailureGroup:
    key: str
    reason: str
    count: int = 0
    kinds: Counter[str] = field(default_factory=Counter)
    examples: list[RouteSource] = field(default_factory=list)

    @property
    def kind_counts(self) -> list[tuple[str, int]]:
        # A template can't call Counter.most_common: a missing key reads as 0 first.
        return self.kinds.most_common()


def failed_sources() -> list[RouteSource]:
    return list(
        RouteSource.objects.filter(processing_status=ProcessingStatus.FAILED)
        .select_related("route")
        .only("pk", "mapy_url", "last_error", "processed_at", "route__id", "route__display_title")
        .order_by("-processed_at", "-pk")
    )


def failure_groups(sources: list[RouteSource] | None = None) -> list[FailureGroup]:
    groups: dict[str, FailureGroup] = {}
    for source in failed_sources() if sources is None else sources:
        reason = failure_reason(source.last_error)
        key = reason_key(reason)
        group = groups.setdefault(key, FailureGroup(key=key, reason=reason))
        group.count += 1
        group.kinds[link_kind(source.mapy_url)[1]] += 1
        if len(group.examples) < GROUP_EXAMPLES:
            group.examples.append(source)
    return sorted(groups.values(), key=lambda group: (-group.count, group.reason))


def sources_in_group(key: str) -> list[int]:
    return [
        source.pk
        for source in failed_sources()
        if reason_key(failure_reason(source.last_error)) == key
    ]


def _status_counts(rows: Any, field_name: str) -> dict[str, int]:
    return {str(row[field_name]): int(row["n"]) for row in rows}


def overview() -> dict[str, Any]:
    now = timezone.now()
    today = timezone.localdate()

    crawl_pages = _status_counts(
        CrawlPageWork.objects.values("status").annotate(n=Count("pk")).order_by(), "status"
    )
    crawl_failures = list(
        CrawlPageWork.objects.filter(status__in=[CrawlPageStatus.FAILED, CrawlPageStatus.EXHAUSTED])
        .exclude(last_error="")
        .order_by("-finished_at", "-pk")
        .values("url", "status", "status_code", "last_error", "finished_at")[:10]
    )

    by_kind: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for url, status in RouteSource.objects.values_list("mapy_url", "processing_status"):
        by_kind[link_kind(url)[1]][str(status)] += 1
    statuses = [choice for choice, _ in ProcessingStatus.choices]
    kind_rows = [
        {
            "kind": label,
            "counts": [by_kind[label].get(status, 0) for status in statuses],
            "total": sum(by_kind[label].values()),
        }
        for label in [label for _, label, _ in LINK_KINDS] + [OTHER_KIND[1]]
        if by_kind.get(label)
    ]
    source_totals = [sum(by_kind[label].get(status, 0) for label in by_kind) for status in statuses]

    attempts = _status_counts(
        ExtractionAttempt.objects.values("status").annotate(n=Count("pk")).order_by(), "status"
    )

    published = Route.objects.filter(lifecycle=RouteLifecycle.PUBLISHED)
    week_ago = today - timedelta(days=6)
    views = (
        RouteEventCounter.objects.filter(
            event=AnalyticsCounter.Event.ROUTE_DETAIL_VIEW, day__gte=today - timedelta(days=29)
        )
        .values("route_id", "route__display_title", "route__thread_title")
        .annotate(total=Sum("count"))
        .order_by("-total")[:20]
    )
    daily = {
        row["day"]: int(row["total"])
        for row in AnalyticsCounter.objects.filter(
            event=AnalyticsCounter.Event.ROUTE_DETAIL_VIEW, day__gte=week_ago
        )
        .values("day")
        .annotate(total=Sum("count"))
    }

    return {
        "generated_at": now,
        "threads": CrawlTask.objects.filter(kind=CrawlTask.Kind.THREAD).order_by("-pk")[:10],
        "crawl": {
            "pages": [
                (status, label, crawl_pages.get(status, 0))
                for status, label in CrawlPageStatus.choices
            ],
            "pages_total": sum(crawl_pages.values()),
            "checkpoints": CrawlCheckpoint.objects.order_by("-last_successful_at")[:10],
            "failures": crawl_failures,
        },
        "sources": {
            "statuses": [label for _, label in ProcessingStatus.choices],
            "rows": kind_rows,
            "totals": source_totals,
            "total": sum(source_totals),
        },
        "imports": [
            (status, label, attempts.get(status, 0))
            for status, label in ExtractionAttempt._meta.get_field("status").choices or []
        ],
        "failure_groups": failure_groups()[:TOP_GROUPS],
        "catalogue": {
            "published": published.count(),
            "last_day": published.filter(created_at__gte=now - timedelta(days=1)).count(),
            "last_week": published.filter(created_at__gte=now - timedelta(days=7)).count(),
        },
        "views": {
            "top": list(views),
            "daily": [
                (week_ago + timedelta(days=offset), daily.get(week_ago + timedelta(days=offset), 0))
                for offset in range(7)
            ],
        },
    }
