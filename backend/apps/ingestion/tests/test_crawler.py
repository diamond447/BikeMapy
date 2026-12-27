import gzip
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.robotparser import RobotFileParser

import httpx
import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.catalogue.models import (
    ForumAuthor,
    ForumPost,
    ForumThread,
    Route,
    RouteSource,
    SourceDenylistEntry,
)
from apps.catalogue.services import quarantine_route
from apps.ingestion.cache import cleanup_expired_crawl_response_bodies
from apps.ingestion.cache_policy import configured_body_retention_seconds
from apps.ingestion.crawler import (
    FORUM_TIMEZONE,
    BeautifulSoupBikeForumParser,
    CrawlBusy,
    CrawlError,
    FetchedPage,
    HttpxPageFetcher,
    HttpxSourceChecker,
    LxmlBikeForumParser,
    PageFetcher,
    PageKind,
    ParsedPost,
    ParsedThread,
    RobotsDenied,
    SourceChecker,
    SourceCheckResult,
    _check_sources,
    import_requested_threads,
    import_thread,
    request_thread_import,
    run_crawl,
)
from apps.ingestion.models import (
    CrawlCheckpoint,
    CrawlPageStatus,
    CrawlPageWork,
    CrawlResponseCache,
    CrawlTask,
    CrawlTaskStatus,
)

pytestmark = pytest.mark.django_db
FIXTURE = Path(__file__).parent / "fixtures" / "thread.html"
THREAD_URL = "https://bikeforum.example/t/42"
REAL_INDEX_FIXTURE = Path(__file__).parent / "fixtures" / "bike_forum_index.html"
REAL_THREAD_FIXTURE = Path(__file__).parent / "fixtures" / "bike_forum_thread.html"
FORUM_2026 = {
    name: (Path(__file__).parent / "fixtures" / f"bike_forum_2026_{name}.html").read_text()
    for name in ("index", "category", "thread")
}
MTBIKER_THREAD = (Path(__file__).parent / "fixtures" / "mtbiker_2026_thread.html").read_text()
MTBIKER_URL = "https://www.mtbiker.cz/forum/mtb-akce-vyjezdy/okruh-kolem-prehrady--50001"


def test_fixture_parser_contract_uses_stable_post_and_source_fields() -> None:
    parsed = BeautifulSoupBikeForumParser().parse(FIXTURE.read_text(), THREAD_URL)
    assert parsed.page_kind == PageKind.THREAD
    assert parsed.title == "Spring ride around Brno"
    assert parsed.external_id == "thread-42"
    assert parsed.next_url == "https://bikeforum.example/t/42?page=2"
    assert parsed.posts[0].url.endswith("#post-7")
    assert parsed.posts[0].author == "rider"
    assert parsed.posts[0].source_urls == ("https://mapy.com/s/demo",)
    assert parsed.posts[0].posted_at == datetime(2025, 4, 12, 10, tzinfo=UTC)
    assert LxmlBikeForumParser().parse(FIXTURE.read_text(), THREAD_URL).title == parsed.title


def test_2026_forum_index_lists_categories_not_actions() -> None:
    index = BeautifulSoupBikeForumParser().parse(
        FORUM_2026["index"], "https://www.bike-forum.cz/forum"
    )
    assert index.page_kind == PageKind.LISTING
    assert index.thread_urls == ()
    assert index.listing_urls == (
        "https://www.bike-forum.cz/forum/kategorie/cestovani",
        "https://www.bike-forum.cz/forum/kategorie/gps",
    )


def test_2026_forum_category_lists_threads_and_the_next_page() -> None:
    category = BeautifulSoupBikeForumParser().parse(
        FORUM_2026["category"], "https://www.bike-forum.cz/forum/kategorie/cestovani"
    )
    assert category.page_kind == PageKind.LISTING
    assert category.thread_urls == (
        "https://www.bike-forum.cz/forum/okruh-kolem-prehrady",
        "https://www.bike-forum.cz/forum/hrebenovka-na-gravelu.html",
    )
    assert category.next_url == "https://www.bike-forum.cz/forum/kategorie/cestovani?strana=2"
    assert category.listing_urls == ("https://www.bike-forum.cz/forum/kategorie/gps",)


def test_2026_forum_thread_posts_have_their_own_ids_authors_dates_and_text() -> None:
    url = "https://www.bike-forum.cz/forum/okruh-kolem-prehrady"
    thread = BeautifulSoupBikeForumParser().parse(FORUM_2026["thread"], url)
    assert thread.page_kind == PageKind.THREAD
    assert thread.title == "Okruh kolem přehrady"
    assert thread.external_id == "okruh-kolem-prehrady"
    first, reply = thread.posts
    assert first.external_id == "1001"
    assert first.url == f"{url}#comment1001"
    assert first.author == "cyklista"
    assert first.author_external_id == "cyklista"
    assert first.author_url == "https://www.bike-forum.cz/profil/u/cyklista"
    assert first.posted_at == datetime(2017, 8, 23, 10, 30, tzinfo=UTC)
    assert first.content == "Trasa vede kolem přehrady: mapa"
    assert first.source_urls == ("https://mapy.com/s/sanitized-route",)
    # The reply links to the post it answers; that link is not its own URL.
    assert reply.url == f"{url}#comment1002"
    assert reply.posted_at == datetime(2018, 1, 2, 8, 5, tzinfo=UTC)
    assert reply.source_urls == ()


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_2026_forum_crawl_walks_categories_and_imports_threads() -> None:
    forum = "https://www.bike-forum.cz/forum"
    empty_listing = "<html><head><title>GPS</title></head><body><h1>GPS</h1></body></html>"
    pages = {
        forum: FORUM_2026["index"],
        f"{forum}/kategorie/cestovani": FORUM_2026["category"],
        f"{forum}/kategorie/gps": empty_listing,
        f"{forum}/kategorie/cestovani?strana=2": empty_listing,
        f"{forum}/okruh-kolem-prehrady": FORUM_2026["thread"],
        f"{forum}/hrebenovka-na-gravelu.html": FORUM_2026["thread"].replace(
            "comment100", "comment200"
        ),
    }
    fetcher = FakeFetcher(pages)
    result = run_crawl(
        start_url=forum,
        max_pages=10,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        kind=CrawlTask.Kind.BACKFILL,
        stream="forum-2026",
    )
    assert result["errors"] == []
    assert result["frontier_remaining"] is False
    assert set(fetcher.urls) == set(pages)
    assert result["threads"] == 2
    assert ForumThread.objects.count() == 2
    assert ForumPost.objects.count() == 4
    assert RouteSource.objects.count() == 1


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_2026_incremental_crawl_does_not_walk_categories() -> None:
    forum = "https://www.bike-forum.cz/forum"
    fetcher = FakeFetcher({forum: FORUM_2026["index"]})
    result = run_crawl(
        start_url=forum,
        max_pages=1,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        stream="incremental-2026",
    )
    assert result["frontier_remaining"] is False
    assert not CrawlPageWork.objects.filter(url__contains="/kategorie/").exists()


class ActivityForum(PageFetcher):
    """Bike-Forum's "latest replies" listing: every thread, the most recently active first."""

    ROOT = "https://www.bike-forum.cz/forum"
    LISTING = f"{ROOT}/prehled/aktualni"

    def __init__(self, active: dict[str, datetime], per_page: int = 5) -> None:
        self.active = active
        self.per_page = per_page
        self.urls: list[str] = []

    def fetch(self, url: str) -> FetchedPage:
        self.urls.append(url)
        if not url.startswith(self.LISTING):
            slug = url.rsplit("/", 1)[1]
            body = FORUM_2026["thread"].replace("comment100", f"comment-{slug}-")
            return FetchedPage(url, body)
        page = int(url.partition("?strana=")[2] or 1)
        threads = sorted(self.active, key=lambda slug: self.active[slug], reverse=True)
        rows = "".join(
            f'<tr><td><a href="/forum/{slug}">{slug}</a></td>'
            f'<td><a href="/forum/{slug}#comment1" class="last-post-link">'
            f"{self._shown(self.active[slug])}</a></td></tr>"
            for slug in threads[(page - 1) * self.per_page : page * self.per_page]
        )
        more = page * self.per_page < len(threads)
        following = f'<a href="/forum/prehled/aktualni?strana={page + 1}">Další</a>' if more else ""
        return FetchedPage(
            url,
            f"<html><body><h1>Nové reakce</h1><table>{rows}</table>"
            f'<ul class="pagination"><li>{following}</li></ul></body></html>',
        )

    @staticmethod
    def _shown(active_at: datetime) -> str:
        local = active_at.astimezone(FORUM_TIMEZONE)
        if local.date() == timezone.now().astimezone(FORUM_TIMEZONE).date():
            return f'<span class="today">dnes</span> {local:%H:%M}'
        return f"{local:%d.%m.%y %H:%M}"

    def crawl(self, max_pages: int = 4) -> list[str]:
        """One scheduled run; returns the addresses it asked for, without the forum's root."""

        before = len(self.urls)
        run_crawl(
            start_url=self.LISTING,
            max_pages=max_pages,
            fetcher=self,
            source_checker=NoopSourceChecker(),
        )
        return [url.removeprefix(f"{self.ROOT}/") for url in self.urls[before:]]


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_incremental_crawl_reaches_a_new_thread_instead_of_walking_the_whole_archive() -> None:
    now = timezone.now()
    # 100 old threads behind three recent ones: 21 listing pages.
    forum = ActivityForum(
        {f"stare-{index}": now - timedelta(days=100 + index) for index in range(100)}
        | {f"nedavne-{index}": now - timedelta(days=1, hours=index) for index in range(3)}
    )
    forum.crawl()
    forum.active["nove"] = now + timedelta(minutes=5)
    later = [url for _ in range(5) for url in forum.crawl()]

    assert "nove" in later
    # Threads without a reply since the previous crawl are not fetched again.
    assert not any(url.startswith(("stare-", "nedavne-")) for url in later)


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_incremental_crawl_follows_the_listing_as_far_as_the_previous_crawl_began() -> None:
    now = timezone.now()
    forum = ActivityForum({"stare": now - timedelta(days=100)})
    forum.crawl()
    # A busy day: two listing pages of new replies.
    forum.active |= {f"nove-{index}": now + timedelta(minutes=5 + index) for index in range(7)}
    seen = forum.crawl(max_pages=20)

    assert {url for url in seen if url.startswith("nove-")} == {f"nove-{i}" for i in range(7)}
    assert "prehled/aktualni?strana=2" in seen


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_incremental_crawl_follows_a_listing_page_of_todays_replies_only() -> None:
    noon = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    with patch("apps.ingestion.crawler.timezone.now", return_value=noon):
        forum = ActivityForum(
            {f"dnes-{index}": noon - timedelta(minutes=index) for index in range(7)}
        )
        seen = forum.crawl(max_pages=20)

    assert {url for url in seen if url.startswith("dnes-")} == {f"dnes-{i}" for i in range(7)}


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_thread_that_failed_for_good_gets_one_more_crawl() -> None:
    now = timezone.now()
    forum = ActivityForum({"stare": now - timedelta(days=100)})
    forum.crawl()
    forum.active |= {"vypadek": now, "smazane": now}
    broken = {f"{forum.ROOT}/vypadek", f"{forum.ROOT}/smazane"}
    fetch = forum.fetch

    def failing(url: str) -> FetchedPage:
        if url in broken:
            forum.urls.append(url)
            raise CrawlError("503")
        return fetch(url)

    with patch.object(forum, "fetch", failing):
        assert "vypadek" in forum.crawl(max_pages=20)
        # Nobody replied since, so the listing alone would not bring them back.
        CrawlTask.objects.update(created_at=now + timedelta(days=1))
        broken.remove(f"{forum.ROOT}/vypadek")
        assert {"vypadek", "smazane"} <= set(forum.crawl(max_pages=20))
        CrawlTask.objects.update(created_at=now + timedelta(days=1))
        assert forum.crawl(max_pages=20) == ["prehled/aktualni"]


@override_settings(BIKEFORUM_DNS_CHECK=False)
def test_incremental_crawl_does_not_skip_what_a_failed_listing_never_showed() -> None:
    now = timezone.now()
    forum = ActivityForum({"stare": now - timedelta(days=100)})
    forum.crawl()
    CrawlTask.objects.update(created_at=now - timedelta(days=3))
    down = FailingFetcher({}, {forum.LISTING})
    for _ in range(3):  # uses up the listing's attempts
        run_crawl(start_url=forum.LISTING, fetcher=down, source_checker=NoopSourceChecker())
    forum.active["behem-vypadku"] = now - timedelta(days=1)

    assert "behem-vypadku" in forum.crawl()


def test_mtbiker_thread_page_maps_to_its_thread_and_reads_wrapped_mapy_links() -> None:
    now = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
    with patch("apps.ingestion.crawler.timezone.now", return_value=now):
        thread = BeautifulSoupBikeForumParser().parse(
            MTBIKER_THREAD, f"{MTBIKER_URL}/page-2?imfrom=bfcz"
        )
    assert thread.page_kind == PageKind.THREAD
    assert thread.url == MTBIKER_URL
    assert thread.external_id == "mtbiker:50001"
    assert thread.title == "Okruh kolem přehrady"
    assert thread.next_url == f"{MTBIKER_URL}/page-3"
    # Links to other topics on mtbiker.cz are not followed.
    assert thread.thread_urls == ()
    assert thread.listing_urls == ()
    opening, first, reply = thread.posts
    # The opening post sits in its own block above the replies (it repeats on every page).
    assert opening.external_id == "2600000"
    assert opening.url == f"{MTBIKER_URL}#post2600000"
    assert opening.author == "zakladatel"
    assert opening.author_external_id == "1200003"
    assert opening.posted_at == datetime(2022, 3, 5, 18, 42, tzinfo=UTC)
    assert opening.source_urls == ("https://mapy.cz/s/opening-route",)
    assert first.external_id == "2600001"
    assert first.url == f"{MTBIKER_URL}/p2600001"
    assert first.author == "cyklista"
    assert first.author_external_id == "1200001"
    assert first.author_url == "https://www.mtbiker.cz/bikeri/cyklista"
    assert first.posted_at == datetime(2022, 7, 13, 18, 58, tzinfo=UTC)
    assert first.source_urls == (
        "https://mapy.cz/s/sanitized-route",
        "https://www.mapy.cz/turisticka?planovani-trasy&x=16.01&y=49.62",
    )
    assert reply.posted_at == datetime(2026, 11, 6, 9, 40, tzinfo=UTC)
    # The wrapped target keeps the markup's "&amp;"; the link text is shortened with "…".
    assert reply.source_urls == (
        "https://mapy.cz/turisticka?planovani-trasy&rc=9lvOHxTn-WhhveCu&x=16.49",
    )


@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        ("https://mapy.cz/s/abc", True),
        ("http://www.mapy.cz/turisticka?planovani-trasy", True),
        ("https://sk.mapy.cz/turisticka?x=1", True),
        ("https://en.mapy.com/s/abc", True),
        ("https://mapy.cz.evil.example/s/abc", False),
        ("https://notmapy.cz/s/abc", False),
        ("https://www.sub.mapy.cz/s/abc", False),
        ("https://user@mapy.cz/s/abc", False),
        ("ftp://mapy.cz/s/abc", False),
    ],
)
def test_mapy_source_hosts_match_what_the_gpx_import_accepts(url: str, accepted: bool) -> None:
    parsed = BeautifulSoupBikeForumParser().parse(
        f'<html><body><h1>T</h1><div class="post" id="comment1"><div class="post-text">'
        f'<a href="{url}">trasa</a></div></div></body></html>',
        "https://www.bike-forum.cz/forum/okruh",
    )
    assert bool(parsed.posts[0].source_urls) is accepted


MTBIKER_COLLAPSED = (
    Path(__file__).parent / "fixtures" / "mtbiker_2026_thread_collapsed.html"
).read_text()
MTBIKER_REPLIES = (Path(__file__).parent / "fixtures" / "mtbiker_2026_replies.html").read_text()
COLLAPSED_URL = "https://www.mtbiker.cz/forum/mtb-akce-vyjezdy/bikepacking-na-zkousku--50100"


def test_mtbiker_thread_lists_only_collapsed_replies_to_fetch() -> None:
    thread = BeautifulSoupBikeForumParser().parse(MTBIKER_COLLAPSED, f"{COLLAPSED_URL}/page-9")
    assert thread.title == "Bikepacking na zkoušku"
    # A post with "0 odpovědí" has nothing to load; the arrow to page 10 is disabled text-less.
    assert thread.reply_urls == (f"{COLLAPSED_URL}/p2700001",)
    assert thread.next_url == ""


def test_mtbiker_replies_fragment_adds_every_reply_to_the_thread() -> None:
    replies = BeautifulSoupBikeForumParser().parse(MTBIKER_REPLIES, f"{COLLAPSED_URL}/p2700001")
    assert replies.page_kind == PageKind.THREAD
    assert replies.url == COLLAPSED_URL
    assert replies.title == ""
    assert replies.external_id == "mtbiker:50100"
    # The whole tree comes at once, so nothing more is left to load.
    assert replies.reply_urls == ()
    assert [post.external_id for post in replies.posts] == ["2700001", "2700002", "2700003"]
    reply = replies.posts[1]
    assert reply.url == f"{COLLAPSED_URL}/p2700002"
    assert reply.author == "etapista"
    assert reply.posted_at == datetime(2023, 9, 28, 19, 5, tzinfo=UTC)
    assert reply.source_urls == ("https://mapy.cz/s/reply-route",)


@override_settings(
    BIKEFORUM_DNS_CHECK=False,
    BIKEFORUM_ALLOWED_ORIGINS=["https://www.bike-forum.cz", "https://www.mtbiker.cz"],
)
def test_mtbiker_crawl_fetches_collapsed_replies_and_keeps_the_thread_title() -> None:
    pages = {COLLAPSED_URL: MTBIKER_COLLAPSED, f"{COLLAPSED_URL}/p2700001": MTBIKER_REPLIES}
    fetcher = FakeFetcher(pages)
    result = run_crawl(
        start_url=COLLAPSED_URL,
        max_pages=10,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        kind=CrawlTask.Kind.BACKFILL,
        stream="mtbiker-replies",
    )
    assert result["errors"] == []
    assert fetcher.urls == [COLLAPSED_URL, f"{COLLAPSED_URL}/p2700001"]
    thread = ForumThread.objects.get()
    assert thread.title == "Bikepacking na zkoušku"
    assert thread.posts.count() == 5  # opening post, two top-level posts, two replies
    source = RouteSource.objects.get()
    assert source.mapy_url == "https://mapy.cz/s/reply-route"
    assert source.posts.get().url == f"{COLLAPSED_URL}/p2700002"


def test_http_fetcher_asks_for_mtbiker_replies_like_the_page_script() -> None:
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /ajax\n")
        seen[str(request.url)] = request.headers.get("X-Requested-With")
        return httpx.Response(200, text=MTBIKER_REPLIES)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, host_rate_limits={})
    with override_settings(
        BIKEFORUM_ALLOWED_ORIGINS=["https://www.mtbiker.cz"], BIKEFORUM_DNS_CHECK=False
    ):
        fetcher.fetch(f"{COLLAPSED_URL}/p2700001")
        fetcher.fetch(COLLAPSED_URL)
    assert seen == {f"{COLLAPSED_URL}/p2700001": "XMLHttpRequest", COLLAPSED_URL: None}
    client.close()


def test_http_fetcher_follows_a_redirect_to_another_allowed_origin() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /external-click/\n")
        if request.url.host == "www.bike-forum.cz":
            return httpx.Response(301, headers={"Location": f"{MTBIKER_URL}?imfrom=bfcz"})
        return httpx.Response(200, text=MTBIKER_THREAD)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, host_rate_limits={})
    with override_settings(
        BIKEFORUM_ALLOWED_ORIGINS=["https://www.bike-forum.cz", "https://www.mtbiker.cz"],
        BIKEFORUM_DNS_CHECK=False,
    ):
        page = fetcher.fetch("https://www.bike-forum.cz/forum/okruh-kolem-prehrady")
    assert page.url == f"{MTBIKER_URL}?imfrom=bfcz"
    # The target's own robots.txt is read before its page.
    assert requested.index("https://www.mtbiker.cz/robots.txt") < requested.index(
        f"{MTBIKER_URL}?imfrom=bfcz"
    )
    client.close()


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(document.domain)//#x",
        "https://attacker.example/phish#post-7",
        "https://mapy.com/s/demo#route",
        "data:text/html,<script>alert(1)</script>#x",
    ],
)
def test_post_and_author_urls_from_user_content_stay_on_the_forum_origin(href: str) -> None:
    body = f"""
    <html><body><h1>Thread</h1>
      <article id="post-9" data-post-id="9">
        <a class="author" href="{href}">rider</a>
        <div class="content">See <a href="{href}">this</a> and
          <a href="https://mapy.com/s/demo">route</a></div>
      </article>
    </body></html>
    """
    parsed = BeautifulSoupBikeForumParser().parse(body, THREAD_URL)
    assert parsed.posts[0].url == f"{THREAD_URL}#post-9"
    assert parsed.posts[0].author_url == ""
    assert parsed.posts[0].source_urls[-1] == "https://mapy.com/s/demo"


def test_index_fixture_discovers_thread_frontier_links() -> None:
    parsed = BeautifulSoupBikeForumParser().parse(
        (FIXTURE.parent / "index.html").read_text(), "https://bikeforum.example/"
    )
    assert parsed.thread_urls == (
        "https://bikeforum.example/t/42",
        "https://bikeforum.example/thread/99",
    )
    assert parsed.page_kind == PageKind.LISTING
    assert parsed.next_url == "https://bikeforum.example/archive?page=2"


def test_empty_final_listing_is_not_imported_as_a_thread() -> None:
    parsed = BeautifulSoupBikeForumParser().parse(
        "<html><head><title>Archive</title></head><body></body></html>",
        "https://bikeforum.example/archive?page=99",
    )
    assert parsed.page_kind == PageKind.LISTING
    assert parsed.thread_urls == ()


def test_sanitized_bike_forum_structure_parses_forum_threads_and_comments() -> None:
    index = BeautifulSoupBikeForumParser().parse(
        REAL_INDEX_FIXTURE.read_text(), "https://www.bike-forum.cz/forum/"
    )
    assert index.page_kind == PageKind.LISTING
    assert index.thread_urls == (
        "https://www.bike-forum.cz/forum/jarni-vylet",
        "https://www.bike-forum.cz/forum/podzimni-okruh",
    )
    assert index.next_url == "https://www.bike-forum.cz/forum/?page=2"

    thread = BeautifulSoupBikeForumParser().parse(
        REAL_THREAD_FIXTURE.read_text(),
        "https://www.bike-forum.cz/forum/jarni-vylet",
    )
    assert thread.page_kind == PageKind.THREAD
    assert thread.external_id == "jarni-vylet"
    assert thread.title == "Jarní výlet kolem Brna"
    assert thread.posts[0].external_id == "123"
    assert thread.posts[0].url.endswith("#comment-123")
    assert thread.posts[0].author == "cyklista"
    assert thread.posts[0].source_urls == ("https://mapy.com/s/sanitized-route",)


def test_reimporting_an_unchanged_page_writes_only_freshness_timestamps() -> None:
    parsed = BeautifulSoupBikeForumParser().parse(FIXTURE.read_text(), THREAD_URL)
    import_thread(parsed)
    with CaptureQueriesContext(connection) as queries:
        import_thread(parsed)
    updates = [query["sql"] for query in queries if query["sql"].startswith("UPDATE")]
    assert len(updates) == 2
    assert any('"catalogue_forumauthor"' in sql and "last_seen_at" in sql for sql in updates)
    assert any('"catalogue_forumthread"' in sql and "last_crawled_at" in sql for sql in updates)
    assert not any('"catalogue_forumpost"' in sql for sql in updates)
    denylist = [
        query["sql"] for query in queries if '"catalogue_sourcedenylistentry"' in query["sql"]
    ]
    # The crawler checks the page's links in one IN query; register_source
    # keeps its own authoritative check per attached source.
    assert len([sql for sql in denylist if " IN (" in sql]) == 1
    assert len(denylist) == 1 + RouteSource.objects.count()


def test_import_is_idempotent_and_keeps_source_provenance() -> None:
    parsed = BeautifulSoupBikeForumParser().parse(FIXTURE.read_text(), THREAD_URL)
    first = import_thread(parsed)
    second = import_thread(parsed)
    assert (first.threads, first.posts, first.authors, first.sources) == (1, 1, 1, 1)
    assert (second.threads, second.posts, second.authors, second.sources) == (0, 0, 0, 0)
    assert ForumThread.objects.count() == 1
    assert ForumPost.objects.count() == ForumAuthor.objects.count() == 1
    assert RouteSource.objects.count() == 1


def test_import_skips_active_denylist_without_creating_source() -> None:
    SourceDenylistEntry.objects.create(source_url="https://mapy.com/s/demo", reason="takedown")
    result = import_thread(BeautifulSoupBikeForumParser().parse(FIXTURE.read_text(), THREAD_URL))
    assert result.denied == 1
    assert RouteSource.objects.count() == 0


def test_source_check_marks_unavailable_without_erasing_success_timestamp() -> None:
    import_thread(BeautifulSoupBikeForumParser().parse(FIXTURE.read_text(), THREAD_URL))
    source = RouteSource.objects.get()
    from apps.catalogue.services import mark_source_available

    mark_source_available(source)
    source.refresh_from_db()
    successful = source.last_successful_check_at
    assert successful is not None

    class UnavailableChecker(SourceChecker):
        def check(self, url: str) -> SourceCheckResult:
            return SourceCheckResult(available=False, status_code=404, error="gone")

    errors = _check_sources({source.pk}, UnavailableChecker())
    source.refresh_from_db()
    assert errors == ["https://mapy.com/s/demo: gone"]
    assert source.source_status == "unavailable"
    assert source.last_successful_check_at == successful


class FakeFetcher(PageFetcher):
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.urls: list[str] = []

    def fetch(self, url: str) -> FetchedPage:
        self.urls.append(url)
        return FetchedPage(url, self.pages[url])

    def close(self) -> None:
        return None


class NoopSourceChecker(SourceChecker):
    def check(self, url: str) -> SourceCheckResult:
        return SourceCheckResult(available=True, status_code=200)


class FailingFetcher(FakeFetcher):
    def __init__(self, pages: dict[str, str], failed: set[str]) -> None:
        super().__init__(pages)
        self.failed = failed

    def fetch(self, url: str) -> FetchedPage:
        if url in self.failed:
            self.urls.append(url)
            raise CrawlError(f"failed {url}")
        return super().fetch(url)


class InterruptedFetcher(FakeFetcher):
    """Simulate a worker process stopping while a frontier item is leased."""

    def fetch(self, url: str) -> FetchedPage:
        self.urls.append(url)
        raise KeyboardInterrupt


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_crawl_advances_checkpoint_and_second_run_resumes() -> None:
    second_html = FIXTURE.read_text().replace('href="/t/42?page=2"', 'href=""')
    fetcher = FakeFetcher(
        {THREAD_URL: FIXTURE.read_text(), "https://bikeforum.example/t/42?page=2": second_html}
    )
    first = run_crawl(
        start_url=THREAD_URL, max_pages=1, fetcher=fetcher, source_checker=NoopSourceChecker()
    )
    assert first["pages"] == 1
    assert CrawlCheckpoint.objects.get(stream="incremental").next_url.endswith("page=2")
    second = run_crawl(
        start_url=THREAD_URL, max_pages=2, fetcher=fetcher, source_checker=NoopSourceChecker()
    )
    assert second["pages"] == 2, second
    assert fetcher.urls == [THREAD_URL, "https://bikeforum.example/t/42?page=2"]
    assert CrawlTask.objects.filter(status=CrawlTaskStatus.COMPLETED).count() == 1


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"],
    BIKEFORUM_DNS_CHECK=False,
    BIKEFORUM_LEASE_SECONDS=60,
)
def test_interrupted_backfill_resumes_expired_frontier_without_duplicate_import() -> None:
    single_page = FIXTURE.read_text().replace('href="/t/42?page=2"', 'href=""')
    interrupted = InterruptedFetcher({THREAD_URL: single_page})
    with pytest.raises(KeyboardInterrupt):
        run_crawl(
            start_url=THREAD_URL,
            max_pages=1,
            kind=CrawlTask.Kind.BACKFILL,
            stream="backfill-interruption",
            fetcher=interrupted,
            source_checker=NoopSourceChecker(),
        )

    checkpoint = CrawlCheckpoint.objects.get(stream="backfill-interruption")
    work = CrawlPageWork.objects.get(url=THREAD_URL)
    task = CrawlTask.objects.get(stream="backfill-interruption")
    assert checkpoint.next_url == THREAD_URL
    assert work.status == CrawlPageStatus.PROCESSING
    assert task.status == CrawlTaskStatus.RUNNING

    # A restarted worker can reclaim the durable lease after its bounded lease
    # expires, exactly as it would after a process or host interruption.
    expired = timezone.now() - timedelta(seconds=1)
    CrawlCheckpoint.objects.filter(pk=checkpoint.pk).update(lease_until=expired)
    CrawlPageWork.objects.filter(pk=work.pk).update(lease_until=expired)
    CrawlTask.objects.filter(pk=task.pk).update(lease_until=expired)
    resumed = run_crawl(
        start_url=THREAD_URL,
        max_pages=1,
        kind=CrawlTask.Kind.BACKFILL,
        stream="backfill-interruption",
        fetcher=FakeFetcher({THREAD_URL: single_page}),
        source_checker=NoopSourceChecker(),
    )

    assert resumed["pages"] == 1
    assert resumed["frontier_remaining"] is False
    assert ForumThread.objects.count() == 1
    assert ForumPost.objects.count() == 1
    assert RouteSource.objects.count() == 1


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_index_page_enqueues_thread_frontier_without_importing_index_as_thread() -> None:
    index_url = "https://bikeforum.example/"
    fetcher = FakeFetcher({index_url: (FIXTURE.parent / "index.html").read_text()})
    result = run_crawl(
        start_url=index_url,
        max_pages=1,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        kind=CrawlTask.Kind.BACKFILL,
        stream="index-frontier",
    )
    assert result["threads"] == 0
    assert set(
        CrawlPageWork.objects.filter(status=CrawlPageStatus.QUEUED).values_list("url", flat=True)
    ) == {
        "https://bikeforum.example/t/42",
        "https://bikeforum.example/thread/99",
        "https://bikeforum.example/archive?page=2",
    }


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_failed_frontier_item_isolated_while_other_pages_continue() -> None:
    index_url = "https://bikeforum.example/"
    pages = {
        index_url: (FIXTURE.parent / "index.html").read_text(),
        "https://bikeforum.example/t/42": FIXTURE.read_text(),
        "https://bikeforum.example/thread/99": FIXTURE.read_text().replace(
            'data-thread-id="thread-42"', 'data-thread-id="thread-99"'
        ),
    }
    fetcher = FailingFetcher(pages, {"https://bikeforum.example/t/42"})
    result = run_crawl(
        start_url=index_url,
        max_pages=3,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        stream="failure-isolation",
    )
    statuses = set(CrawlPageWork.objects.values_list("status", flat=True))
    assert CrawlPageStatus.FAILED in statuses
    assert CrawlPageStatus.SUCCEEDED in statuses
    assert result["errors"]
    assert CrawlTask.objects.get(pk=result["task_id"]).status == CrawlTaskStatus.FAILED


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"],
    BIKEFORUM_DNS_CHECK=False,
    BIKEFORUM_PAGE_ATTEMPTS=1,
)
def test_exhausted_frontier_is_not_resumed_or_reset() -> None:
    fetcher = FailingFetcher({THREAD_URL: FIXTURE.read_text()}, {THREAD_URL})
    first = run_crawl(
        start_url=THREAD_URL,
        max_pages=1,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        stream="exhausted",
    )
    first_work = CrawlPageWork.objects.get(task_id=first["task_id"])
    assert first_work.status == CrawlPageStatus.EXHAUSTED
    assert first_work.attempts == 1

    second = run_crawl(
        start_url=THREAD_URL,
        max_pages=1,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        stream="exhausted",
    )
    second_work = CrawlPageWork.objects.get(task_id=second["task_id"])
    assert second["task_id"] != first["task_id"]
    assert second_work.attempts == 1
    first_work.refresh_from_db()
    assert first_work.status == CrawlPageStatus.EXHAUSTED


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"],
    BIKEFORUM_DNS_CHECK=False,
    BIKEFORUM_PAGE_ATTEMPTS=2,
)
def test_crawl_starts_over_after_its_last_page_fails_for_good() -> None:
    """A deleted thread at the end of the frontier must not become every later start."""

    gone = "https://bikeforum.example/t/42?page=2"
    fetcher = FailingFetcher({THREAD_URL: FIXTURE.read_text()}, {gone})

    def crawl(max_pages: int = 10) -> dict[str, object]:
        return run_crawl(
            start_url=THREAD_URL,
            max_pages=max_pages,
            fetcher=fetcher,
            source_checker=NoopSourceChecker(),
        )

    crawl(max_pages=2)
    # One attempt is left, so the next run still retries the page instead of starting over.
    assert CrawlCheckpoint.objects.get(stream="incremental").next_url == gone
    crawl()
    assert fetcher.urls == [THREAD_URL, gone, gone]
    assert CrawlCheckpoint.objects.get(stream="incremental").next_url == ""

    crawl(max_pages=1)
    assert fetcher.urls[-1] == THREAD_URL


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_stale_worker_cannot_commit_thread_after_lease_takeover() -> None:
    class TakeoverParser(BeautifulSoupBikeForumParser):
        def parse(self, body: str, url: str) -> ParsedThread:
            parsed = super().parse(body, url)
            CrawlCheckpoint.objects.filter(stream="stale-worker").update(lease_token="takeover")
            return parsed

    with pytest.raises(CrawlBusy):
        run_crawl(
            start_url=THREAD_URL,
            max_pages=1,
            fetcher=FakeFetcher({THREAD_URL: FIXTURE.read_text()}),
            parser=TakeoverParser(),
            source_checker=NoopSourceChecker(),
            stream="stale-worker",
        )
    assert ForumThread.objects.count() == 0


def test_stream_lease_prevents_concurrent_cursor_overwrite() -> None:
    checkpoint = CrawlCheckpoint.objects.create(
        stream="leased",
        next_url="https://bikeforum.example/",
        lease_token="other",
        lease_until=timezone.now() + timedelta(minutes=5),
    )
    with pytest.raises(CrawlBusy):
        run_crawl(start_url=checkpoint.next_url, stream="leased", max_pages=1)


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@bikeforum.example/",
        "https://@bikeforum.example/",
        "https://bikeforum.example:8443/",
        "http://bikeforum.example/",
    ],
)
def test_crawl_url_rejects_userinfo_http_and_unconfigured_ports(url: str) -> None:
    with pytest.raises(CrawlError):
        HttpxPageFetcher(client=httpx.Client(), rate_limit=0).fetch(url)


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_malformed_page_is_recorded_and_does_not_raise() -> None:
    fetcher = FakeFetcher({THREAD_URL: "<html><body>broken</body></html>"})
    result = run_crawl(
        start_url=THREAD_URL,
        max_pages=1,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        stream="bad-page",
    )
    assert result["errors"]
    assert CrawlCheckpoint.objects.get(stream="bad-page").last_error


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_obeys_robots_and_reuses_cache() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /t/\nDisallow: /private\n")
        return httpx.Response(200, text=FIXTURE.read_text(), headers={"ETag": '"v1"'})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, cache_ttl=3600)
    page = fetcher.fetch(THREAD_URL)
    repeated = fetcher.fetch(THREAD_URL)
    assert page.body == repeated.body
    assert requests == ["https://bikeforum.example/robots.txt", THREAD_URL]
    fetcher._robots.clear()
    with patch.object(fetcher, "_robots_for") as robots:
        robots.return_value = RobotFileParser()
        robots.return_value.parse(["User-agent: *", "Disallow: /t/"])
        with pytest.raises(RobotsDenied):
            fetcher.fetch(THREAD_URL)
    with pytest.raises(RobotsDenied):
        fetcher.fetch("https://bikeforum.example/private")
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_reads_gzip_encoded_robots_and_pages() -> None:
    """A compressed robots.txt must not read as unreadable (and so disallow everything)."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = (
            b"User-agent: *\nDisallow: /private\n"
            if request.url.path == "/robots.txt"
            else FIXTURE.read_bytes()
        )
        return httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "text/html; charset=utf-8"},
            content=gzip.compress(body),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0)
    page = fetcher.fetch(THREAD_URL)
    assert page.body == FIXTURE.read_text()
    with pytest.raises(RobotsDenied):
        fetcher.fetch("https://bikeforum.example/private")
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_rejects_cross_host_redirect() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    with pytest.raises(CrawlError, match="Unsafe redirect"):
        HttpxPageFetcher(client=client, rate_limit=0).fetch(THREAD_URL)
    with pytest.raises(CrawlError, match="configured BikeForum origins"):
        HttpxPageFetcher(client=client, rate_limit=0).fetch("https://evil.example/")
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_redirect_returns_and_caches_final_url_for_parser() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/final"})
        return httpx.Response(200, text=FIXTURE.read_text())

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0)
    first = fetcher.fetch("https://bikeforum.example/start")
    second = fetcher.fetch("https://bikeforum.example/start")
    assert first.url == second.url == "https://bikeforum.example/final"
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_retries_transient_response_with_backoff_and_ua() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(503 if len(calls) == 2 else 200, text="ok")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(
        client=client, timeout=7, rate_limit=0, retries=1, backoff=0.01, cache_ttl=0
    )
    with patch("apps.ingestion.crawler.time.sleep") as sleep:
        assert fetcher.fetch(THREAD_URL).body == "ok"
    assert calls[-1].headers["user-agent"].startswith("BikeMapyBot")
    assert fetcher.timeout == 7
    assert sleep.call_count >= 1
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_stops_consuming_an_oversized_page() -> None:
    consumed: list[bytes] = []

    class Chunks(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for chunk in (b"12", b"34", b"567"):
                consumed.append(chunk)
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=Chunks())

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, max_bytes=3)
    with pytest.raises(CrawlError, match="byte limit"):
        fetcher.fetch(THREAD_URL)
    assert consumed == [b"12", b"34"]
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_caps_robots_response_before_parsing() -> None:
    consumed: list[bytes] = []

    class Chunks(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for chunk in (b"12", b"34", b"567"):
                consumed.append(chunk)
                yield chunk

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/plain"}, stream=Chunks())

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, max_bytes=3)
    with pytest.raises(CrawlError, match="byte limit"):
        fetcher.fetch(THREAD_URL)
    assert consumed == [b"12", b"34"]
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_does_not_return_an_oversized_cached_304() -> None:
    CrawlResponseCache.objects.create(
        url=THREAD_URL,
        final_url=THREAD_URL,
        status_code=200,
        body="oversized",
        fetched_at=timezone.now() - timedelta(hours=2),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(304)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, cache_ttl=1, max_bytes=3)
    with pytest.raises(CrawlError, match="byte limit"):
        fetcher.fetch(THREAD_URL)
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=True
)
def test_http_fetcher_rechecks_dns_and_pacing_for_each_attempt() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        attempts += 1
        return httpx.Response(503 if attempts == 1 else 200, text="ok")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, retries=1, backoff=0)
    with (
        patch.object(fetcher, "_validate_url") as validate,
        patch.object(fetcher, "_wait") as wait,
    ):
        assert fetcher.fetch(THREAD_URL).body == "ok"
    # Initial URL validation, robots validation, then one validation and one
    # pacing event immediately before each of the two page attempts.
    assert validate.call_count == 4
    assert wait.call_count == 3
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
)
def test_http_fetcher_uses_conditional_cache_validators() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(304)

    CrawlResponseCache.objects.create(
        url=THREAD_URL,
        final_url=THREAD_URL,
        status_code=200,
        body="cached",
        etag='"v1"',
        last_modified="Wed, 01 Jan 2025 00:00:00 GMT",
        fetched_at=timezone.now() - timedelta(hours=2),
    )
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, cache_ttl=1)
    assert fetcher.fetch(THREAD_URL).body == "cached"
    assert seen[-1].headers["if-none-match"] == '"v1"'
    assert seen[-1].headers["if-modified-since"] == "Wed, 01 Jan 2025 00:00:00 GMT"
    client.close()


@override_settings(BIKEFORUM_CACHE_BODY_RETENTION_SECONDS=24 * 3600)
def test_cache_cleanup_is_bounded_and_preserves_conditional_metadata() -> None:
    now = timezone.now()
    old = CrawlResponseCache.objects.create(
        url="https://bikeforum.example/old",
        final_url="https://bikeforum.example/final",
        status_code=200,
        body="old body",
        etag='"old"',
        last_modified="Wed, 01 Jan 2025 00:00:00 GMT",
        checksum="old-checksum",
        fetched_at=now - timedelta(days=2),
    )
    newer = CrawlResponseCache.objects.create(
        url="https://bikeforum.example/newer",
        status_code=200,
        body="new body",
        etag='"new"',
        fetched_at=now - timedelta(days=2),
    )

    result = cleanup_expired_crawl_response_bodies(now=now, limit=1)

    assert result["cleared"] == 1
    assert result["remaining"] == 1
    old.refresh_from_db()
    assert old.body == ""
    assert (old.final_url, old.etag, old.last_modified, old.checksum) == (
        "https://bikeforum.example/final",
        '"old"',
        "Wed, 01 Jan 2025 00:00:00 GMT",
        "old-checksum",
    )
    newer.refresh_from_db()
    assert newer.body == "new body"


def test_cache_body_expiry_uses_a_partial_index() -> None:
    expiry_index = next(
        index
        for index in CrawlResponseCache._meta.indexes
        if index.name == "ingestion_c_body_expiry_idx"
    )

    assert expiry_index.fields == ["body_expires_at", "id"]
    assert expiry_index.condition == models.Q(body_expires_at__isnull=False)


@override_settings(BIKEFORUM_CACHE_BODY_RETENTION_SECONDS=86401)
def test_cache_body_retention_setting_cannot_exceed_24_hours() -> None:
    assert settings.CRAWLER_CACHE_BODY_RETENTION_MAX_SECONDS == 24 * 3600
    with pytest.raises(ValueError, match="between 1 and 86400 seconds"):
        configured_body_retention_seconds()


@override_settings(BIKEFORUM_CACHE_BODY_RETENTION_SECONDS=0)
def test_cache_body_retention_setting_must_be_positive() -> None:
    with pytest.raises(ValueError, match="between 1 and 86400 seconds"):
        configured_body_retention_seconds()


def test_cache_cleanup_is_scheduled() -> None:
    from apps.ingestion.tasks import cleanup_crawl_response_cache

    assert settings.CELERY_BEAT_SCHEDULE["cleanup-crawler-response-cache"] == {
        "task": "bikemapy.ingestion.cleanup_crawl_response_cache",
        "schedule": 3600,
    }

    old = CrawlResponseCache.objects.create(
        url="https://bikeforum.example/scheduled-cleanup",
        status_code=200,
        body="old body",
        fetched_at=timezone.now() - timedelta(days=2),
    )
    assert cleanup_crawl_response_cache(limit=1)["cleared"] == 1
    old.refresh_from_db()
    assert old.body == ""


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"],
    BIKEFORUM_DNS_CHECK=False,
)
def test_metadata_only_cache_retries_without_validators_after_304() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, text="fresh body", headers={"ETag": '"v2"'})

    CrawlResponseCache.objects.create(
        url=THREAD_URL,
        final_url=THREAD_URL,
        status_code=200,
        body="",
        etag='"v1"',
        fetched_at=timezone.now() - timedelta(days=2),
    )
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, cache_ttl=1)
    assert fetcher.fetch(THREAD_URL).body == "fresh body"
    assert seen[-2].headers["if-none-match"] == '"v1"'
    assert "if-none-match" not in seen[-1].headers
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"],
    BIKEFORUM_DNS_CHECK=False,
)
def test_empty_response_has_no_body_expiry_or_cleanup_index_entry() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0)

    assert fetcher.fetch(THREAD_URL).body == ""

    cache_entry = CrawlResponseCache.objects.get(url=THREAD_URL)
    assert cache_entry.body_expires_at is None
    assert not CrawlResponseCache.objects.filter(
        pk=cache_entry.pk, body_expires_at__isnull=False
    ).exists()
    cache_entry.body = "restored temporarily"
    cache_entry.save(update_fields=["body"])
    cache_entry.body = ""
    cache_entry.save(update_fields=["body"])
    cache_entry.refresh_from_db()
    assert cache_entry.body_expires_at is None
    client.close()


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"],
    BIKEFORUM_DNS_CHECK=False,
    BIKEFORUM_CACHE_BODY_RETENTION_SECONDS=24 * 3600,
)
def test_body_backed_304_does_not_extend_body_retention_deadline() -> None:
    expiry = timezone.now() + timedelta(hours=1)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(304)

    cache_entry = CrawlResponseCache.objects.create(
        url=THREAD_URL,
        final_url=THREAD_URL,
        status_code=200,
        body="cached",
        etag='"v1"',
        fetched_at=timezone.now() - timedelta(hours=2),
        body_expires_at=expiry,
    )
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, cache_ttl=1)

    assert fetcher.fetch(THREAD_URL).body == "cached"

    cache_entry.refresh_from_db()
    assert cache_entry.fetched_at > expiry - timedelta(hours=2)
    assert cache_entry.body_expires_at == expiry
    client.close()


def test_stale_metadata_save_cannot_restore_a_concurrent_cache_deadline() -> None:
    now = timezone.now()
    initial_expiry = now + timedelta(hours=1)
    cache_entry = CrawlResponseCache.objects.create(
        url="https://bikeforum.example/race",
        status_code=200,
        body="original",
        fetched_at=now,
        body_expires_at=initial_expiry,
    )
    stale = CrawlResponseCache.objects.get(pk=cache_entry.pk)

    fresh_expiry = now + timedelta(days=1)
    CrawlResponseCache.objects.filter(pk=cache_entry.pk).update(
        body="fresh", body_expires_at=fresh_expiry
    )
    stale.fetched_at = now + timedelta(minutes=1)
    stale.save(update_fields=["fetched_at"])

    cache_entry.refresh_from_db()
    assert (cache_entry.body, cache_entry.body_expires_at) == ("fresh", fresh_expiry)


def test_stale_metadata_save_cannot_resurrect_body_after_cleanup() -> None:
    now = timezone.now()
    cache_entry = CrawlResponseCache.objects.create(
        url="https://bikeforum.example/cleanup-race",
        status_code=200,
        body="original",
        fetched_at=now - timedelta(days=1),
        body_expires_at=now - timedelta(minutes=1),
    )
    stale = CrawlResponseCache.objects.get(pk=cache_entry.pk)

    assert cleanup_expired_crawl_response_bodies(now=now)["cleared"] == 1
    stale.fetched_at = now + timedelta(minutes=1)
    stale.save(update_fields=["fetched_at"])

    cache_entry.refresh_from_db()
    assert cache_entry.body == ""
    assert cache_entry.body_expires_at is None


def test_http_fetcher_paces_requests() -> None:
    fetcher = HttpxPageFetcher(client=httpx.Client(), rate_limit=2)
    with patch("apps.ingestion.crawler.time.monotonic", side_effect=[0.0, 0.0, 2.0, 2.0]) as clock:
        with patch("apps.ingestion.crawler.time.sleep") as sleep:
            fetcher._wait(THREAD_URL)
            fetcher._wait(THREAD_URL)
    assert sleep.call_args_list[0].args[0] == 2
    assert clock.call_count == 4
    fetcher.close()


def test_http_fetcher_paces_each_host_and_slower_where_configured() -> None:
    fetcher = HttpxPageFetcher(
        client=httpx.Client(), rate_limit=2, host_rate_limits={"www.mtbiker.cz": 5}
    )
    with patch("apps.ingestion.crawler.time.monotonic", return_value=100.0):
        with patch("apps.ingestion.crawler.time.sleep") as sleep:
            fetcher._wait("https://www.bike-forum.cz/forum")
            fetcher._wait("https://www.mtbiker.cz/forum/a/b--1")
            fetcher._wait("https://www.mtbiker.cz/forum/a/b--1/page-2")
    # First request per host: no wait; the second mtbiker.cz request waits its 5 s.
    assert [call.args[0] for call in sleep.call_args_list] == [5.0]
    fetcher.close()


def test_http_fetcher_waits_for_retry_after_on_429() -> None:
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "11"}, text="Too many requests."),
            httpx.Response(200, text=FIXTURE.read_text()),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return next(responses)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    fetcher = HttpxPageFetcher(client=client, rate_limit=0, retries=2, backoff=1)
    with (
        override_settings(
            BIKEFORUM_ALLOWED_ORIGINS=["https://bikeforum.example"], BIKEFORUM_DNS_CHECK=False
        ),
        patch("apps.ingestion.crawler.time.sleep") as sleep,
    ):
        page = fetcher.fetch(THREAD_URL)
    assert page.status_code == 200
    assert 11.0 in [call.args[0] for call in sleep.call_args_list]
    client.close()


def test_source_checker_rejects_noncanonical_urls_and_response_policy() -> None:
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, text="ok", headers={"content-type": "application/json"})
    )
    checker = HttpxSourceChecker(client=httpx.Client(transport=transport), rate_limit=0)
    assert checker.check("http://mapy.com/s/demo").available is False
    assert checker.check("https://www.mapy.com/s/demo").available is False
    with patch(
        "apps.ingestion.crawler.socket.getaddrinfo",
        return_value=[(0, 0, 0, "", ("93.184.216.34", 443))],
    ):
        assert checker.check("https://mapy.com/s/demo").error == "unexpected content type"
    checker.close()


def test_source_checker_rejects_empty_userinfo() -> None:
    checker = HttpxSourceChecker(client=httpx.Client(), rate_limit=0)
    assert checker.check("https://@mapy.com/s/demo").error == "unsafe or non-canonical Mapy URL"
    checker.close()


def test_source_checker_follows_mapy_redirects_only_and_rejects_oversized_payloads() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/s/short":
            # Mapy short links redirect to the full map URL.
            return httpx.Response(301, headers={"Location": "/cs/turisticka?x=16.0&y=49.6"})
        if request.url.path == "/s/away":
            return httpx.Response(302, headers={"Location": "https://evil.example/map"})
        if request.url.path == "/s/loop":
            return httpx.Response(302, headers={"Location": "/s/loop"})
        if request.url.path == "/s/big":
            return httpx.Response(200, content=b"too long", headers={"content-type": "text/html"})
        return httpx.Response(200, content=b"ok", headers={"content-type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    checker = HttpxSourceChecker(client=client, rate_limit=0, max_bytes=3)
    public = [(0, 0, 0, "", ("93.184.216.34", 443))]
    with patch("apps.ingestion.crawler.socket.getaddrinfo", return_value=public):
        assert checker.check("https://mapy.com/s/big").error == "source response too large"
        assert checker.check("https://mapy.com/s/short").available is True
        assert "https://mapy.com/cs/turisticka?x=16.0&y=49.6" in requested
        away = checker.check("https://mapy.com/s/away")
        assert away.available is False
        assert "https://evil.example/map" not in requested
        assert checker.check("https://mapy.com/s/loop").error == "too many redirects"
    checker.close()


def test_source_checker_rechecks_dns_and_paces_each_retry() -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(
            503 if requests == 1 else 200,
            text="ok",
            headers={"content-type": "text/html"},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    checker = HttpxSourceChecker(client=client, rate_limit=1, retries=1, backoff=0)
    public = [(0, 0, 0, "", ("93.184.216.34", 443))]
    with (
        patch("apps.ingestion.crawler.socket.getaddrinfo", return_value=public) as dns,
        patch("apps.ingestion.crawler.time.sleep") as sleep,
        patch("apps.ingestion.crawler.time.monotonic", return_value=0.0),
    ):
        assert checker.check("https://mapy.com/s/demo").available
    assert dns.call_count == 2
    # The two one-second sleeps are pacing immediately before each request;
    # the zero-second sleep between them is the retry backoff.
    assert [call.args[0] for call in sleep.call_args_list] == [1, 0, 1]
    checker.close()


def test_source_checker_stops_consuming_an_oversized_stream() -> None:
    consumed: list[bytes] = []

    class Chunks(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for chunk in (b"12", b"34", b"567"):
                consumed.append(chunk)
                yield chunk

    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": "text/html"}, stream=Chunks())
        ),
        follow_redirects=False,
    )
    checker = HttpxSourceChecker(client=client, rate_limit=0, max_bytes=3)
    public = [(0, 0, 0, "", ("93.184.216.34", 443))]
    with patch("apps.ingestion.crawler.socket.getaddrinfo", return_value=public):
        result = checker.check("https://mapy.com/s/demo")
    assert result.error == "source response too large"
    assert consumed == [b"12", b"34"]
    checker.close()


class RedirectingFetcher(FakeFetcher):
    """Return a page under the URL it redirected to, as HttpxPageFetcher does."""

    def __init__(self, pages: dict[str, str], redirects: dict[str, str]) -> None:
        super().__init__(pages)
        self.redirects = redirects

    def fetch(self, url: str) -> FetchedPage:
        self.urls.append(url)
        final = self.redirects.get(url, url)
        return FetchedPage(final, self.pages[final])


@override_settings(
    BIKEFORUM_ALLOWED_ORIGINS=["https://www.bike-forum.cz", "https://www.mtbiker.cz"],
    BIKEFORUM_DNS_CHECK=False,
)
def test_backfill_follows_threads_moved_to_mtbiker_through_all_their_pages() -> None:
    category = "https://www.bike-forum.cz/forum/kategorie/cestovani"
    moved = "https://www.bike-forum.cz/forum/okruh-kolem-prehrady"
    last_page = (
        MTBIKER_THREAD.replace("Další strana", "Předchozí strana")
        .replace("2600001", "2600011")
        .replace("2600002", "2600012")
    )
    pages = {
        category: FORUM_2026["category"].replace(
            "/forum/hrebenovka-na-gravelu.html", "/forum/okruh-kolem-prehrady"
        ),
        f"{category}?strana=2": "<html><head><title>x</title></head><body><h1>x</h1></body></html>",
        f"{MTBIKER_URL}?imfrom=bfcz": MTBIKER_THREAD,
        f"{MTBIKER_URL}/page-3": last_page,
        "https://www.bike-forum.cz/forum/kategorie/gps": "<html><head><title>g</title></head>",
    }
    fetcher = RedirectingFetcher(pages, {moved: f"{MTBIKER_URL}?imfrom=bfcz"})
    result = run_crawl(
        start_url=category,
        max_pages=10,
        fetcher=fetcher,
        source_checker=NoopSourceChecker(),
        kind=CrawlTask.Kind.BACKFILL,
        stream="moved-threads",
    )
    assert result["errors"] == []
    assert result["frontier_remaining"] is False
    assert f"{MTBIKER_URL}/page-3" in fetcher.urls
    thread = ForumThread.objects.get(external_id="mtbiker:50001")
    assert thread.url == MTBIKER_URL
    # The opening post repeats on both pages but is stored once.
    assert ForumPost.objects.filter(thread=thread).count() == 5
    assert set(RouteSource.objects.values_list("mapy_url", flat=True)) == {
        "https://mapy.cz/s/opening-route",
        "https://mapy.cz/s/sanitized-route",
        "https://mapy.cz/turisticka?planovani-trasy&rc=9lvOHxTn-WhhveCu&x=16.49",
        "https://www.mapy.cz/turisticka?planovani-trasy&x=16.01&y=49.62",
    }


def test_a_malformed_link_does_not_lose_the_rest_of_the_page() -> None:
    page = (
        "<html><head><title>Vlákno</title></head><body><h1>Vlákno</h1>"
        '<article data-post-id="1"><a href="http://[broken">rozbitý odkaz</a>'
        '<a href="https://mapy.cz/s/after-broken">trasa</a></article></body></html>'
    )
    parsed = BeautifulSoupBikeForumParser().parse(
        page, "https://www.bike-forum.cz/forum/vlakno-s-rozbitym-odkazem"
    )
    assert [post.source_urls for post in parsed.posts] == [("https://mapy.cz/s/after-broken",)]


def test_long_planned_route_links_are_stored_and_overlong_ones_skipped() -> None:
    # A planned route with many waypoints runs past 1000 characters.
    long_route = "https://mapy.cz/turisticka?planovani-trasy&rc=" + "9qkmAxUlGU" * 140
    overlong = "https://mapy.cz/turisticka?vlastni-body&ut=" + "bod" * 700
    page = (
        "<html><head><title>Vlákno</title></head><body><h1>Vlákno</h1>"
        f'<article data-post-id="1"><a href="{long_route}">trasa</a>'
        f'<a href="{overlong}">body</a><a href="https://mapy.cz/s/short">krátká</a>'
        "</article></body></html>"
    )
    result = import_thread(
        BeautifulSoupBikeForumParser().parse(page, "https://www.bike-forum.cz/forum/dlouhe")
    )
    assert 1000 < len(long_route) <= 2000 < len(overlong)
    assert set(RouteSource.objects.values_list("mapy_url", flat=True)) == {
        long_route,
        "https://mapy.cz/s/short",
    }
    assert result.errors == ["Mapy link longer than 2000 characters"]
    assert ForumThread.objects.count() == ForumPost.objects.count() == 1


def test_page_with_a_quarantined_route_is_crawled_again_without_an_error() -> None:
    source_url = "https://mapy.com/s/quarantined"

    def page(number: int) -> ParsedThread:
        return ParsedThread(
            url=f"https://forum.example/t{number}",
            title="Ride",
            page_kind=PageKind.THREAD,
            posts=(
                ParsedPost(url=f"https://forum.example/t{number}#1", source_urls=(source_url,)),
            ),
        )

    import_thread(page(1))
    route = Route.objects.get()
    quarantine_route(route, reason="High-confidence spatial duplicate; awaiting moderation.")
    assert import_thread(page(1)).errors == []
    # Another post with the same link is recorded, also while the route is not public.
    assert import_thread(page(2)).errors == []
    assert RouteSource.objects.get().posts.count() == 2
    assert Route.objects.count() == 1


BIKE_FORUM_URL = "https://www.bike-forum.cz/forum/kudy-na-vsetinsko-1"


@override_settings(BIKEFORUM_DNS_CHECK=False, BIKEFORUM_CHECK_SOURCES=False)
def test_requested_thread_is_imported_whole_and_alone() -> None:
    # The page links its category, which a backfill would walk.
    task = request_thread_import(f" {BIKE_FORUM_URL}#comment3328643 ")
    assert request_thread_import(BIKE_FORUM_URL) == task
    fetcher = FakeFetcher({BIKE_FORUM_URL: FORUM_2026["thread"]})
    with (
        patch("apps.ingestion.crawler.HttpxPageFetcher", return_value=fetcher),
        patch("apps.ingestion.crawler.dispatch_sources", return_value={"queued": 0}),
    ):
        assert import_requested_threads() == {"imported": 1, "with_errors": 0}
        assert import_requested_threads() == {"imported": 0, "with_errors": 0}
        task.refresh_from_db()
        assert task.status == CrawlTaskStatus.COMPLETED
        assert list(task.frontier.values_list("url", flat=True)) == [BIKE_FORUM_URL]
        assert RouteSource.objects.exists()
        # Asking again reads the thread again, for its new posts.
        assert request_thread_import(BIKE_FORUM_URL) != task
        assert import_requested_threads() == {"imported": 1, "with_errors": 0}


@override_settings(BIKEFORUM_DNS_CHECK=False, BIKEFORUM_CHECK_SOURCES=False, BIKEFORUM_MAX_PAGES=1)
def test_requested_thread_with_a_broken_link_continues_on_the_next_run() -> None:
    task = request_thread_import(f"{MTBIKER_URL}/page-3")
    assert task.start_url == MTBIKER_URL
    fetcher = FakeFetcher({MTBIKER_URL: MTBIKER_THREAD, f"{MTBIKER_URL}/page-2": MTBIKER_THREAD})
    with (
        patch("apps.ingestion.crawler.HttpxPageFetcher", return_value=fetcher),
        patch("apps.ingestion.crawler._check_sources", return_value=["HTTP 404"]),
        patch("apps.ingestion.crawler.dispatch_sources", return_value={"queued": 0}),
        override_settings(BIKEFORUM_CHECK_SOURCES=True),
    ):
        assert import_requested_threads() == {"imported": 0, "with_errors": 1}
        first = task.frontier.filter(status=CrawlPageStatus.SUCCEEDED).count()
        import_requested_threads()
    assert first == 1
    assert task.frontier.exclude(status=CrawlPageStatus.QUEUED).count() == 2


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://example.com/forum/x",
        "https://www.bike-forum.cz/forum/kategorie/cestovani",
        "https://mapy.com/s/abc",
        "http://[",
    ],
)
def test_only_a_forum_thread_can_be_requested(url: str) -> None:
    with pytest.raises(ValidationError):
        request_thread_import(url)
    assert not CrawlTask.objects.exists()
