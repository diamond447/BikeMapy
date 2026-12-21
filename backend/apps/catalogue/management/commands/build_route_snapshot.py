from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.catalogue.snapshot import build_route_snapshot


class Command(BaseCommand):
    help = "Write the static route map (PMTiles) when the public routes changed."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--force", action="store_true", help="Rebuild even when no route changed."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            result = build_route_snapshot(force=options["force"])
        except RuntimeError as exc:
            raise CommandError(str(exc)) from exc
        if result.built:
            self.stdout.write(
                f"built {result.version}: {result.routes} routes, {result.tiles} tiles, "
                f"{result.size} bytes"
            )
        else:
            self.stdout.write(f"unchanged {result.version}")
