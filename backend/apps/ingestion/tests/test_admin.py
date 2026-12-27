from __future__ import annotations

# mypy: disable-error-code="import-untyped"
import pytest
from django.test import Client, override_settings

from apps.accounts.admin import owner_admin_site
from apps.accounts.tests.test_admin_integrity import oauth_session, owner
from apps.catalogue.models import Route, RouteSource
from apps.ingestion.models import (
    CrawlCheckpoint,
    CrawlPageStatus,
    CrawlPageWork,
    CrawlTask,
    ExtractionAttempt,
)

pytestmark = pytest.mark.django_db


@override_settings(GITHUB_OWNER_IDS=frozenset({"12345"}))
def test_owner_follows_crawl_progress_read_only() -> None:
    task = CrawlTask.objects.create(start_url="https://www.bike-forum.cz/forum/kategorie/cestovani")
    for index, status in enumerate(
        [CrawlPageStatus.QUEUED, CrawlPageStatus.QUEUED, CrawlPageStatus.SUCCEEDED, "exhausted"]
    ):
        CrawlPageWork.objects.create(
            task=task, url=f"https://www.mtbiker.cz/forum/a/b--1/page-{index}", status=status
        )
    CrawlCheckpoint.objects.create(stream="backfill:test")
    source = RouteSource.objects.create(
        route=Route.objects.create(), mapy_url="https://mapy.com/s/admin-crawl"
    )
    ExtractionAttempt.objects.create(source=source, source_url=source.mapy_url)
    user = owner()
    client = Client()
    client.force_login(user)
    oauth_session(client, user)

    tasks = client.get("/admin/ingestion/crawltask/")
    assert tasks.status_code == 200
    row = tasks.content.decode().split('class="field-pages_queued">', 1)[1]
    assert row.startswith("2<")
    assert 'class="field-pages_done">1<' in tasks.content.decode()
    assert 'class="field-pages_failed">1<' in tasks.content.decode()
    for path in ("crawlpagework", "crawlcheckpoint", "extractionattempt"):
        assert client.get(f"/admin/ingestion/{path}/").status_code == 200
    page = CrawlPageWork.objects.first()
    assert page is not None
    assert client.get(f"/admin/ingestion/crawlpagework/{page.pk}/change/").status_code == 200

    request = client.get("/").wsgi_request
    request.user = user
    for model in (CrawlTask, CrawlPageWork, CrawlCheckpoint, ExtractionAttempt):
        model_admin = owner_admin_site._registry[model]
        assert not model_admin.has_add_permission(request)
        assert not model_admin.has_change_permission(request)
        assert not model_admin.has_delete_permission(request)


@override_settings(GITHUB_OWNER_IDS=frozenset({"12345"}))
def test_owner_adds_a_forum_thread() -> None:
    user = owner()
    client = Client()
    client.force_login(user)
    oauth_session(client, user)
    url = "https://www.bike-forum.cz/forum/kudy-na-vsetinsko-1"

    response = client.post("/admin/pipeline/add-thread/", {"url": url}, follow=True)
    assert "Queued" in response.content.decode()
    assert url in response.content.decode()
    task = CrawlTask.objects.get()
    assert (task.kind, task.status, task.start_url) == ("thread", "pending", url)

    response = client.post(
        "/admin/pipeline/add-thread/", {"url": "https://mapy.com/s/abc"}, follow=True
    )
    assert "not on Bike-Forum" in response.content.decode()
    assert CrawlTask.objects.count() == 1


def test_non_owner_cannot_see_crawl_progress() -> None:
    client = Client()
    client.force_login(owner("99999"))
    assert client.get("/admin/ingestion/crawlpagework/").status_code in (302, 403)
