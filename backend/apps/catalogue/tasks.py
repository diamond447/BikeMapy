"""Celery tasks for the catalogue."""

from __future__ import annotations

from typing import Any

from celery import shared_task  # type: ignore[import-untyped]
from django.db import connection

from .snapshot import build_route_snapshot


@shared_task(name="bikemapy.catalogue.build_route_snapshot")  # type: ignore[untyped-decorator]
def build_route_snapshot_task() -> dict[str, Any]:
    if connection.vendor != "postgresql":
        return {"built": False, "skipped": "needs PostGIS"}
    result = build_route_snapshot()
    return {"built": result.built, "version": result.version}
