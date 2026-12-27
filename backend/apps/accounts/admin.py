"""A dedicated Django Admin site that admits only the configured owner."""

from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.admin import AdminSite
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, URLResolver, path, reverse
from django.views.decorators.http import require_POST

from .authorization import is_owner

PERIODIC_TASKS_LAST_RUN_KEY = "deployment:periodic-tasks:last-run"


def deployment_mode() -> dict[str, Any]:
    """Describe how this deployment runs background work, for the admin index."""

    lean = not settings.BACKGROUND_JOBS_ENABLED
    return {
        "lean": lean,
        "tasks": "inline, from host cron" if lean else "Celery worker and beat",
        "cache": "PostgreSQL" if lean else "Redis",
        "crawl": "scheduled" if settings.CRAWLER_ENABLED else "off (catalogue frozen)",
        "periodic_tasks_last_run": cache.get(PERIODIC_TASKS_LAST_RUN_KEY) if lean else None,
    }


@require_POST
def publish_view(request: HttpRequest) -> HttpResponse:
    from apps.catalogue.publishing import request_publication

    try:
        request_publication()
    except OSError as exc:
        messages.error(request, f"The host cannot be asked to publish: {exc.strerror}.")
    else:
        messages.success(request, "Publishing starts within a few seconds.")
    return HttpResponseRedirect(reverse("owner_admin:index"))


class OwnerAdminSite(AdminSite):
    site_header = "BikeMapy owner administration"
    site_title = "BikeMapy admin"
    index_title = "Catalogue and moderation"

    def index(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> TemplateResponse:
        from apps.catalogue.publishing import publication

        return super().index(
            request,
            {
                **(extra_context or {}),
                "deployment": deployment_mode(),
                "publication": publication(),
            },
        )

    def get_urls(self) -> list[URLResolver | URLPattern]:
        from apps.ingestion.admin_views import add_thread_view, pipeline_view, requeue_group_view

        return [
            path("publish/", self.admin_view(publish_view), name="publish"),  # type: ignore[no-untyped-call]
            path("pipeline/", self.admin_view(pipeline_view), name="pipeline"),  # type: ignore[no-untyped-call]
            path(
                "pipeline/add-thread/",
                self.admin_view(add_thread_view),  # type: ignore[no-untyped-call]
                name="pipeline_add_thread",
            ),
            path(
                "pipeline/requeue/<str:key>/",
                self.admin_view(requeue_group_view),  # type: ignore[no-untyped-call]
                name="pipeline_requeue",
            ),
            *super().get_urls(),
        ]

    def has_permission(self, request: HttpRequest) -> bool:
        return bool(is_owner(request.user, request))

    def admin_view(self, view, cacheable=False):  # type: ignore[no-untyped-def]
        guarded_view = super().admin_view(view, cacheable=cacheable)

        def owner_guard(request, *args, **kwargs):  # type: ignore[no-untyped-def]
            if getattr(request.user, "is_authenticated", False) and not self.has_permission(
                request
            ):
                return HttpResponseForbidden("Administrative access is restricted to the owner.")
            return guarded_view(request, *args, **kwargs)

        return owner_guard


owner_admin_site = OwnerAdminSite(name="owner_admin")
