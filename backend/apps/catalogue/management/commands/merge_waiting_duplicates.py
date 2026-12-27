from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.catalogue.deduplication import similar_versions
from apps.catalogue.models import ProcessingStatus, Route, RouteLifecycle, RouteVersion
from apps.catalogue.services import merge_imported_duplicate


class Command(BaseCommand):
    help = (
        "Merge quarantined import duplicates into the public routes they repeat. Run "
        "repair_catalogue --reimport-variants first: older imports stored the same default "
        "route for links that share different alternatives."
    )

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--apply", action="store_true", help="Write the changes.")

    def handle(self, *args: Any, **options: Any) -> None:
        # Exactly the reason extract_gpx writes, so a person's own quarantine is left alone.
        waiting = Route.objects.filter(
            lifecycle=RouteLifecycle.QUARANTINED,
            quarantine_reason="High-confidence spatial duplicate; awaiting moderation.",
        ).exclude(sources__canonical_route_links__active=True)
        merged = left = 0
        for route in waiting.order_by("pk"):
            version = (
                RouteVersion.objects.filter(
                    source__route=route, technical_status=ProcessingStatus.VALID
                )
                .order_by("-created_at", "-pk")
                .first()
            )
            canonical = None
            with transaction.atomic():
                for match, result in similar_versions(version) if version else []:
                    if version and result.duplicate:
                        canonical = merge_imported_duplicate(version, match.route_id)
                    if canonical is not None:
                        break
                if not options["apply"]:
                    transaction.set_rollback(True)
            if canonical is None:
                left += 1
                self.stdout.write(f"{route.pk}: needs a decision")
            else:
                merged += 1
                self.stdout.write(f"{route.pk}: same as {canonical.pk}")
        verb = "Merged" if options["apply"] else "Would merge"
        self.stdout.write(f"{verb} {merged}, left {left}.")
        if not options["apply"]:
            self.stdout.write("Nothing was written; run again with --apply.")
