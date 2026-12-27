"""One-time repair of routes imported by older versions."""

from __future__ import annotations

import time
from typing import Any

from django.core.management.base import BaseCommand

from apps.catalogue.models import Route, RouteLifecycle, RouteSource
from apps.ingestion.dispatch import queue_reimport
from apps.ingestion.gpx import shares_route_variant


class Command(BaseCommand):
    help = "Import again the routes that older exporters returned wrong."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--reimport-flat",
            action="store_true",
            help=(
                "Import again the routes at 0 m from start to end: exports without "
                "elevations, which older exporters wrote as zeros."
            ),
        )

        parser.add_argument(
            "--reimport-variants",
            action="store_true",
            help=(
                "Ask Mapy.com about every link and import again the routes shared as "
                "another alternative than the default one, which older exporters returned."
            ),
        )
        parser.add_argument("--pause", type=float, default=0.5, help="Seconds between links.")

    def handle(self, *args: Any, **options: Any) -> None:
        routes = (
            Route.objects.filter(
                lifecycle=RouteLifecycle.PUBLISHED, current_approved_version__isnull=False
            )
            .select_related("current_approved_version__source")
            .order_by("created_at")
        )
        flat: set[int] = set()
        links: dict[int, str] = {}
        for route in routes.iterator(chunk_size=100):
            version = route.current_approved_version
            assert version is not None  # filtered above
            if version.elevation_profile and all(
                point["elevation_m"] == 0 for point in version.elevation_profile
            ):
                flat.add(version.source_id)
            links[version.source_id] = version.source.mapy_url
        self.stdout.write(f"{len(links)} routes; {len(flat)} have no elevations")
        if options["reimport_flat"]:
            self.stdout.write(f"queued {queue_reimport(flat)} of them for another import")
        if options["reimport_variants"]:
            # A route quarantined as a duplicate may be one only because the default route
            # was imported for both links.
            links.update(
                RouteSource.objects.filter(
                    route__lifecycle=RouteLifecycle.QUARANTINED,
                    route__quarantine_reason__startswith="High-confidence spatial duplicate",
                ).values_list("pk", "mapy_url")
            )
            variants = queued = unreachable = 0
            for source_id, url in links.items():
                try:
                    if shares_route_variant(url):
                        variants += 1
                        queued += queue_reimport({source_id})
                except Exception as exc:  # one dead link must not stop the rest
                    unreachable += 1
                    self.stderr.write(f"{url}: {exc}")
                time.sleep(options["pause"])
            self.stdout.write(
                f"{variants} share an alternative ({unreachable} links not resolved); "
                f"queued {queued} for another import"
            )
