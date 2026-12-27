# mypy: disable-error-code="import-untyped"

import json
from pathlib import Path
from typing import Any

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from rest_framework import serializers

from apps.catalogue.models import Route
from apps.reports.serializers import CollectedReportSerializer
from apps.reports.services import DuplicateReport, store_report


class Command(BaseCommand):
    help = "Import the reports the static site took (deploy/collect-reports.sh)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("directory", type=Path, help="Imported files are deleted from it.")

    def handle(self, *args: Any, **options: Any) -> None:
        imported = duplicates = unknown = 0
        broken: list[str] = []
        for path in sorted(options["directory"].glob("*.json")):
            try:
                serializer = CollectedReportSerializer(data=json.loads(path.read_bytes()))
                serializer.is_valid(raise_exception=True)
                values = serializer.validated_data
                route = Route.objects.get(pk=values.pop("route"))
                store_report(route, **values)
                imported += 1
            except DuplicateReport:
                duplicates += 1
            except Route.DoesNotExist:
                # A removed route keeps its row, so this id was never one: the site
                # cannot check it, and one such file would fail every later run.
                unknown += 1
            except (ValueError, ValidationError, serializers.ValidationError):
                # Kept, so nothing a visitor wrote is lost to a bug here.
                broken.append(path.name)
                continue
            path.unlink()
        self.stdout.write(f"{imported} imported, {duplicates} duplicates, {unknown} for no route")
        if broken:
            raise CommandError(f"not imported, still in the directory: {', '.join(broken)}")
