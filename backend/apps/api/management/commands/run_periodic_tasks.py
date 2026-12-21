"""Run the Celery beat schedule once, in-process, for lean deployments."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.accounts.admin import PERIODIC_TASKS_LAST_RUN_KEY
from config.celery import app

CRAWL_TASK = "bikemapy.ingestion.incremental_bikeforum_crawl"
# Lean deployments run this every few minutes from its own timer
# (deploy/build-route-snapshot.sh), so a failure there doesn't fail this run too.
OWN_TIMER_TASKS = frozenset({"bikemapy.catalogue.build_route_snapshot"})


class Command(BaseCommand):
    help = "Run every scheduled task once without a Celery worker (lean mode, from cron)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--with-crawl",
            action="store_true",
            help="Also run the incremental BikeForum crawl (schedule it daily, not hourly).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        app.loader.import_default_modules()
        failed = []
        crawl = options["with_crawl"] and settings.CRAWLER_ENABLED
        if options["with_crawl"] and not crawl:
            self.stdout.write(f"{CRAWL_TASK}: skipped (CRAWLER_ENABLED=false)")
        for entry in settings.CELERY_BEAT_SCHEDULE.values():
            name = entry["task"]
            if (name == CRAWL_TASK and not crawl) or name in OWN_TIMER_TASKS:
                continue
            result = app.tasks[name].apply()
            if result.failed():
                failed.append(name)
                self.stderr.write(f"{name}: failed ({type(result.result).__name__})")
            else:
                self.stdout.write(f"{name}: ok")
        if failed:
            raise CommandError(f"{len(failed)} periodic task(s) failed")
        cache.set(PERIODIC_TASKS_LAST_RUN_KEY, timezone.now(), timeout=None)
