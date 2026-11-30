"""Owner-only read views of the crawler and the GPX import, to follow their progress."""

from typing import Any

from django.contrib import admin
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest

from apps.accounts.admin import owner_admin_site
from apps.catalogue.admin import OwnerModelAdmin

from .models import (
    CrawlCheckpoint,
    CrawlPageStatus,
    CrawlPageWork,
    CrawlTask,
    ExtractionAttempt,
)


class ReadOnlyAdmin(OwnerModelAdmin):
    """Every field read-only: the crawler and the import own these rows."""

    # Filter options show how many rows each one holds.
    show_facets = admin.ShowFacets.ALWAYS

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        return [field.name for field in self.model._meta.fields]


@admin.register(CrawlTask, site=owner_admin_site)
class CrawlTaskAdmin(ReadOnlyAdmin):
    list_display = (
        "id",
        "kind",
        "status",
        "start_url",
        "pages_queued",
        "pages_done",
        "pages_failed",
        "pages_processed",
        "attempts",
        "created_at",
        "finished_at",
    )
    list_filter = ("status", "kind")
    search_fields = ("start_url", "stream")
    ordering = ("-created_at", "-pk")

    def get_queryset(self, request: HttpRequest) -> QuerySet[CrawlTask]:
        queryset: QuerySet[CrawlTask] = super().get_queryset(request)
        return queryset.annotate(
            queued_count=Count(
                "frontier",
                filter=Q(frontier__status__in=[CrawlPageStatus.QUEUED, CrawlPageStatus.PROCESSING]),
            ),
            done_count=Count("frontier", filter=Q(frontier__status=CrawlPageStatus.SUCCEEDED)),
            failed_count=Count(
                "frontier",
                filter=Q(frontier__status__in=[CrawlPageStatus.FAILED, CrawlPageStatus.EXHAUSTED]),
            ),
        )

    @admin.display(description="Queued", ordering="queued_count")
    def pages_queued(self, obj: Any) -> int:
        return int(obj.queued_count)

    @admin.display(description="Done", ordering="done_count")
    def pages_done(self, obj: Any) -> int:
        return int(obj.done_count)

    @admin.display(description="Failed", ordering="failed_count")
    def pages_failed(self, obj: Any) -> int:
        return int(obj.failed_count)


@admin.register(CrawlPageWork, site=owner_admin_site)
class CrawlPageWorkAdmin(ReadOnlyAdmin):
    list_display = ("url", "status", "status_code", "attempts", "finished_at", "task")
    list_filter = ("status", "task__kind")
    search_fields = ("url", "last_error")
    ordering = ("-finished_at", "-pk")
    list_select_related = ("task",)


@admin.register(CrawlCheckpoint, site=owner_admin_site)
class CrawlCheckpointAdmin(ReadOnlyAdmin):
    list_display = ("stream", "page_number", "last_successful_at", "updated_at")
    search_fields = ("stream", "next_url")
    ordering = ("-updated_at",)


@admin.register(ExtractionAttempt, site=owner_admin_site)
class ExtractionAttemptAdmin(ReadOnlyAdmin):
    list_display = ("source_url", "status", "attempt_number", "created_at", "finished_at")
    list_filter = ("status",)
    search_fields = ("source_url", "error")
    ordering = ("-created_at", "-pk")
    list_select_related = ("source",)
    raw_id_fields = ("source", "version")
