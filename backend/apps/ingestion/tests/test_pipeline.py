from __future__ import annotations

# mypy: disable-error-code="import-untyped"
import pytest
from django.test import Client, override_settings
from django.utils import timezone

from apps.accounts.tests.test_admin_integrity import oauth_session, owner
from apps.analytics.models import AnalyticsCounter, RouteEventCounter
from apps.catalogue.models import ProcessingStatus, Route, RouteSource
from apps.ingestion.models import CrawlPageWork, CrawlTask, ExtractionAttempt, ExtractionStatus
from apps.ingestion.pipeline import failure_groups, failure_reason, link_kind

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://mapy.cz/s/abcdef", "short"),
        ("https://mapy.cz/turisticka?planovani-trasy&rc=9lvO&x=1", "planned"),
        ("https://mapy.cz/zakladni?planovani-trasy&dim=5eec", "saved"),
        ("https://mapy.cz/zakladni?mereni-vzdalenosti&rm=9pcN", "measure"),
        ("https://mapy.cz/turisticka?vlastni-body&ut=bod", "points"),
        ("https://mapy.cz/#!x=1&y=2", "legacy"),
        ("https://mapy.cz/turisticka?x=1&y=2", "other"),
    ],
)
def test_link_kinds(url: str, kind: str) -> None:
    assert link_kind(url)[0] == kind


def test_failure_reasons_group_by_kind_of_error() -> None:
    first = failure_reason("Expected a redirect from https://mapy.cz/s/abc, got HTTP 200\nTrace")
    second = failure_reason("Expected a redirect from https://mapy.cz/s/xyz, got HTTP 200")
    assert first == second == "Expected a redirect from <url> got HTTP N"
    assert failure_reason("") == "(no error recorded)"


def failed_source(url: str, error: str, attempts: int = 3) -> RouteSource:
    source = RouteSource.objects.create(
        route=Route.objects.create(),
        mapy_url=url,
        processing_status=ProcessingStatus.FAILED,
        last_error=error,
    )
    for number in range(1, attempts + 1):
        ExtractionAttempt.objects.create(
            source=source,
            source_url=url,
            status=ExtractionStatus.FAILED,
            attempt_number=number,
        )
    return source


@override_settings(GITHUB_OWNER_IDS=frozenset({"12345"}))
def test_pipeline_page_shows_progress_and_retries_a_failure_group() -> None:
    task = CrawlTask.objects.create(start_url="https://www.bike-forum.cz/forum/kategorie/cestovani")
    CrawlPageWork.objects.create(
        task=task, url="https://www.mtbiker.cz/forum/a/b--1", status="queued"
    )
    redirect = [
        failed_source(f"https://mapy.cz/s/r{index}", f"Expected a redirect, got HTTP 200 ({index})")
        for index in range(3)
    ]
    other = failed_source("https://mapy.cz/zakladni?mereni-vzdalenosti&rm=9pcN", "Not a route")
    route = redirect[0].route
    AnalyticsCounter.objects.create(
        day=timezone.localdate(), event=AnalyticsCounter.Event.ROUTE_DETAIL_VIEW, count=4
    )
    RouteEventCounter.objects.create(
        day=timezone.localdate(), route=route, event="route_detail_view", count=4
    )
    user = owner()
    client = Client()
    client.force_login(user)
    oauth_session(client, user)

    assert 'href="/admin/pipeline/"' in client.get("/admin/").content.decode()
    page = client.get("/admin/pipeline/")
    assert page.status_code == 200
    html = page.content.decode()
    for section in ("pipeline-crawl", "pipeline-sources", "pipeline-failures", "pipeline-views"):
        assert f'id="{section}"' in html
    assert "Expected a redirect, got HTTP N (N)" in html
    assert f"/admin/catalogue/route/{route.pk}/change/" in html

    groups = failure_groups()
    assert [group.count for group in groups] == [3, 1]
    # Retrying needs a POST; a GET changes nothing.
    assert client.get(f"/admin/pipeline/requeue/{groups[0].key}/").status_code == 405
    response = client.post(f"/admin/pipeline/requeue/{groups[0].key}/")
    assert response.status_code == 302
    for source in redirect:
        latest = source.extraction_attempts.order_by("-attempt_number").first()
        assert latest is not None
        assert (latest.attempt_number, latest.status) == (4, ExtractionStatus.QUEUED)
    assert other.extraction_attempts.filter(status=ExtractionStatus.QUEUED).count() == 0
    # A second click finds them queued already and adds nothing.
    client.post(f"/admin/pipeline/requeue/{groups[0].key}/")
    assert ExtractionAttempt.objects.filter(status=ExtractionStatus.QUEUED).count() == 3


def test_non_owner_cannot_open_or_trigger_the_pipeline() -> None:
    source = failed_source("https://mapy.cz/s/locked", "Expected a redirect")
    client = Client()
    client.force_login(owner("99999"))
    key = failure_groups()[0].key
    assert client.get("/admin/pipeline/").status_code in (302, 403)
    assert client.post(f"/admin/pipeline/requeue/{key}/").status_code in (302, 403)
    assert not source.extraction_attempts.filter(status=ExtractionStatus.QUEUED).exists()
