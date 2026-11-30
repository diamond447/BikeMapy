"""The owner's pipeline overview and its one action: retry a group of failed imports."""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.http import require_POST

from .dispatch import queue_manual_retry
from .pipeline import overview, sources_in_group


def pipeline_view(request: HttpRequest) -> HttpResponse:
    from apps.accounts.admin import owner_admin_site

    context = {
        **owner_admin_site.each_context(request),
        "title": "Pipeline",
        "overview": overview(),
    }
    return TemplateResponse(request, "admin/pipeline.html", context)


@require_POST
def requeue_group_view(request: HttpRequest, key: str) -> HttpResponse:
    source_ids = sources_in_group(key)
    if not source_ids:
        messages.warning(request, "No failed sources are left in that group.")
    else:
        result = queue_manual_retry(source_ids)
        messages.success(
            request,
            f"Queued {result['queued']} of {len(source_ids)} sources for another import "
            f"({result['skipped']} skipped: unavailable, removed or already queued). "
            "The next maintenance run sends them.",
        )
    return HttpResponseRedirect(reverse("owner_admin:pipeline"))
