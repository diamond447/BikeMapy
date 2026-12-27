"""Polite, resumable crawling of BikeForum pages.

``PageFetcher`` handles the network and ``BikeForumParser`` the markup. Each
page is committed on its own, so a stopped worker resumes where it left off.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import re
import socket
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from lxml import etree  # type: ignore[import-untyped]
from lxml import html as lxml_html

from apps.catalogue.models import (
    ForumAuthor,
    ForumPost,
    ForumThread,
    Route,
    RouteLifecycle,
    RouteSource,
    SourceDenylistEntry,
)
from apps.catalogue.services import (
    SourceDeniedError,
    TitleContext,
    apply_generated_title,
    mark_source_available,
    mark_source_unavailable,
    register_source,
)

from .cache_policy import configured_body_retention_seconds
from .dispatch import dispatch_sources
from .models import (
    CrawlCheckpoint,
    CrawlPageStatus,
    CrawlPageWork,
    CrawlResponseCache,
    CrawlTask,
    CrawlTaskStatus,
)


class CrawlError(RuntimeError):
    """A recoverable fetch or crawl error."""


class RobotsDenied(CrawlError):
    """The site's robots policy does not permit this URL."""


@dataclass(frozen=True)
class FetchedPage:
    url: str
    body: str
    status_code: int = 200
    from_cache: bool = False


@dataclass(frozen=True)
class ParsedPost:
    url: str
    external_id: str = ""
    author: str = ""
    author_external_id: str = ""
    author_url: str = ""
    posted_at: datetime | None = None
    content: str = ""
    source_urls: tuple[str, ...] = ()


class PageKind(StrEnum):
    THREAD = "thread"
    LISTING = "listing"


@dataclass(frozen=True)
class ParsedThread:
    url: str
    title: str
    external_id: str = ""
    locality: str = ""
    posts: tuple[ParsedPost, ...] = ()
    next_url: str = ""
    thread_urls: tuple[str, ...] = ()
    # Further listing pages to walk, such as the forum's category pages.
    listing_urls: tuple[str, ...] = ()
    # When each listed thread was last replied to, where the listing says so.
    thread_activity: tuple[tuple[str, datetime], ...] = ()
    # mtbiker.cz posts whose collapsed replies are fetched separately.
    reply_urls: tuple[str, ...] = ()
    page_kind: PageKind = PageKind.THREAD


class BikeForumParser(ABC):
    """Explicit parser contract, independent of HTTP and persistence."""

    @abstractmethod
    def parse(self, body: str, url: str) -> ParsedThread:
        raise NotImplementedError


def _text(node: Any) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _absolute(base: str, href: str) -> str:
    """The link made absolute, or "" for an address urllib cannot read (e.g. a stray "[")."""

    if not href:
        return ""
    try:
        return urljoin(base, href)
    except ValueError:
        return ""


def _is_mapy_host(hostname: str | None) -> bool:
    """mapy.cz and mapy.com, also www. or a language subdomain (sk., en.), as the GPX import."""

    host = (hostname or "").lower().rstrip(".")
    if host in {"mapy.com", "mapy.cz"}:
        return True
    parts = host.split(".")
    return (
        len(parts) == 3
        and parts[1] == "mapy"
        and parts[2] in {"com", "cz"}
        and (parts[0] == "www" or (len(parts[0]) == 2 and parts[0].isalpha()))
    )


def _source_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and "@" not in parsed.netloc
        and port in {None, 80, 443}
        and _is_mapy_host(parsed.hostname)
    )


def _canonical_source_url(url: str) -> str:
    """One form per Mapy source: HTTPS, no port, no fragment (it names a forum post)."""

    parsed = urlparse(url)
    return urlunparse(
        parsed._replace(scheme="https", netloc=(parsed.hostname or "").lower(), fragment="")
    )


# mtbiker.cz wraps every external link as /external-click/<kind>/<id>/<base64url target>/<hash>.
# robots.txt disallows fetching that path, so the target is read from the link itself.
_EXTERNAL_CLICK = re.compile(r"^/external-click/[^/]+/[0-9]+/([A-Za-z0-9_-]+)")
# A Mapy link written as plain text, with or without a scheme.
_TEXT_MAPY_URL = re.compile(
    r"(?:https?://)?(?:[a-z]{2,3}\.)?mapy\.(?:cz|com)/[^\s<>\"'()\[\]{}]+", re.IGNORECASE
)


def _unwrap_external_link(url: str) -> str:
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    host = (parsed.hostname or "").lower()
    match = _EXTERNAL_CLICK.match(parsed.path)
    if not match or not (host == "mtbiker.cz" or host.endswith(".mtbiker.cz")):
        return url
    encoded = match.group(1)
    try:
        target = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return url
    if not target.startswith(("http://", "https://")):
        return url
    # mtbiker encodes the link as it appears in the markup, query separators as "&amp;".
    return target.replace("&amp;", "&")


def _post_source_urls(base: str, node: Any) -> tuple[str, ...]:
    """Mapy links of one post: linked (also through mtbiker's wrapper) or written as text."""

    links: list[str] = []
    for anchor in node.select("a[href]"):
        link = _unwrap_external_link(_absolute(base, str(anchor.get("href", ""))))
        if _source_url(link):
            links.append(_canonical_source_url(link))
    for text in node.find_all(string=True):
        if text.find_parent("a") is not None:
            continue
        for match in _TEXT_MAPY_URL.findall(str(text)):
            link = match if match.lower().startswith("http") else f"https://{match}"
            link = link.rstrip(".,;:!?…")
            if _source_url(link):
                links.append(_canonical_source_url(link))
    return tuple(dict.fromkeys(links))


def _effective_port(parsed: Any) -> int:
    return parsed.port or (443 if parsed.scheme.lower() == "https" else 80)


def _same_origin(base: str, target: str) -> bool:
    try:
        left, right = urlparse(base), urlparse(target)
        return (
            left.scheme.lower() == right.scheme.lower()
            and (left.hostname or "").lower() == (right.hostname or "").lower()
            and _effective_port(left) == _effective_port(right)
        )
    except ValueError:
        return False


MAX_SOURCE_URL_LENGTH = RouteSource._meta.get_field("mapy_url").max_length or 2000

# Single-segment /forum/<x> paths that are forum pages or actions, not threads.
FORUM_RESERVED_SLUGS = frozenset(
    {"kategorie", "prehled", "pridat-tema", "pridat-prispevek", "nahlasit-prispevek", "tema"}
)
FORUM_TIMEZONE = ZoneInfo("Europe/Prague")


# mtbiker.cz, where Bike-Forum moved many threads: /forum/<category>/<slug>--<id>[/page-<n>]
_MTBIKER_THREAD_PATH = re.compile(r"/forum/[^/]+/[^/]+--([0-9]+)(?:/page-[0-9]+)?")
# A post's own URL; asked for as the page script does, it returns the post with all its replies.
_MTBIKER_REPLIES_PATH = re.compile(r"/forum/[^/]+/[^/]+--([0-9]+)/p([0-9]+)")


def _is_mtbiker(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "mtbiker.cz" or host.endswith(".mtbiker.cz")


def _is_thread_url(url: str) -> bool:
    """Recognize known thread paths without treating ``/forum/`` or its actions as one."""

    try:
        path = urlparse(url).path.rstrip("/")
    except ValueError:
        return False
    if _is_mtbiker(url):
        return bool(_MTBIKER_THREAD_PATH.fullmatch(path))
    forum_thread = re.fullmatch(r"/forum/([^/]+)", path)
    return bool(
        re.search(r"/(?:thread|t)/[^/?#]+$", path)
        or (forum_thread and forum_thread.group(1) not in FORUM_RESERVED_SLUGS)
    )


def _is_mtbiker_replies(url: str) -> bool:
    """A post's replies on mtbiker.cz, which the thread page leaves collapsed."""

    try:
        path = urlparse(url).path.rstrip("/")
    except ValueError:
        return False
    return _is_mtbiker(url) and bool(_MTBIKER_REPLIES_PATH.fullmatch(path))


def _mtbiker_thread_url(url: str) -> str:
    """The thread's first page: no /page-<n>, post, query or fragment, so every page maps to it."""

    parsed = urlparse(url)
    path = re.sub(r"/(?:page-|p)[0-9]+/?$", "", parsed.path)
    return urlunparse(parsed._replace(path=path, params="", query="", fragment=""))


_MTBIKER_RELATIVE_DAYS = {"dnes": 0, "včera": 1, "předevčírem": 2}


def _mtbiker_posted_at(value: str, now: datetime | None = None) -> datetime | None:
    """Parse "13. 7. 2022 o 20:58" and "Dnes/Včera/Předevčírem o 8:19" (Czech local time)."""

    value = " ".join(value.split())
    match = re.fullmatch(
        r"([0-9]{1,2})\.\s*([0-9]{1,2})\.\s*([0-9]{4})\s+o\s+([0-9]{1,2}):([0-9]{2})", value
    )
    try:
        if match:
            day, month, year, hour, minute = (int(part) for part in match.groups())
            return datetime(year, month, day, hour, minute, tzinfo=FORUM_TIMEZONE)
        match = re.fullmatch(r"(\w+)\s+o\s+([0-9]{1,2}):([0-9]{2})", value)
        if match and match.group(1).lower() in _MTBIKER_RELATIVE_DAYS:
            local_now = (now or timezone.now()).astimezone(FORUM_TIMEZONE)
            day_value = local_now.date() - timedelta(
                days=_MTBIKER_RELATIVE_DAYS[match.group(1).lower()]
            )
            return datetime(
                day_value.year,
                day_value.month,
                day_value.day,
                int(match.group(2)),
                int(match.group(3)),
                tzinfo=FORUM_TIMEZONE,
            )
    except ValueError:
        return None
    return None


def _is_listing_url(url: str) -> bool:
    """Recognize Bike-Forum category pages, which list the threads of one category."""

    try:
        path = urlparse(url).path.rstrip("/")
    except ValueError:
        return False
    return bool(re.fullmatch(r"/forum/kategorie/[^/]+", path))


def _configured_origin(url: str) -> tuple[str, str, int | None]:
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise CrawlError(f"Unsafe crawl URL: {url}") from exc
    # Also rejects empty userinfo (``https://@host``).
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or "@" in parsed.netloc:
        raise CrawlError(f"Unsafe crawl URL: {url}")
    try:
        host, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise CrawlError(f"Unsafe crawl URL: {url}") from exc
    if not host:
        raise CrawlError(f"Unsafe crawl URL: {url}")
    configured = getattr(settings, "BIKEFORUM_ALLOWED_ORIGINS", ["https://www.bike-forum.cz"])

    def key(value: str) -> tuple[str, str, int]:
        item = urlparse(value)
        return (
            item.scheme.lower(),
            (item.hostname or "").lower(),
            item.port or (443 if item.scheme == "https" else 80),
        )

    requested = (
        parsed.scheme.lower(),
        host.lower(),
        port or (443 if parsed.scheme == "https" else 80),
    )
    if requested not in {key(origin) for origin in configured}:
        raise CrawlError(f"Crawl URL is outside configured BikeForum origins: {url}")
    effective_port = port or (443 if parsed.scheme.lower() == "https" else 80)
    return f"{parsed.scheme.lower()}://{host.lower()}:{effective_port}", host, port


def _posted_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            # Bike-Forum shows Czech local time: "23.8.2017 12:30", in listings "23.8.17 12:30".
            for pattern in ("%d.%m.%Y %H:%M", "%d.%m.%y %H:%M"):
                try:
                    return datetime.strptime(value.strip(), pattern).replace(tzinfo=FORUM_TIMEZONE)
                except ValueError:
                    continue
            return None
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


class BeautifulSoupBikeForumParser(BikeForumParser):
    """Parse Bike-Forum's listings and comment-based threads."""

    def parse(self, body: str, url: str) -> ParsedThread:
        soup = BeautifulSoup(body, "lxml")
        if _is_mtbiker(url):
            return self._parse_mtbiker(soup, url)
        title_node = soup.select_one("h1, span.title, .thread-title, [data-thread-title]")
        title = _text(title_node) or _text(soup.title)
        if not title:
            raise CrawlError(f"No thread title found in {url}")
        thread_node = soup.select_one("[data-thread-id]")
        external_id = str(thread_node.get("data-thread-id", "")) if thread_node else ""
        if not external_id:
            match = re.search(r"(?:/thread/|/t/|/forum/)([^/?#]+)", url)
            external_id = match.group(1) if match else ""
        locality = _text(soup.select_one("[data-locality], .locality"))
        post_nodes = soup.select("article, .post, div.comment, [data-post-id]")
        posts: list[ParsedPost] = []
        for index, node in enumerate(post_nodes):
            post_id = str(node.get("data-post-id", ""))
            raw_node_id = str(node.get("id", ""))
            if not post_id and raw_node_id:
                post_id = re.sub(r"^(?:post|comment|p)[-_]?(?=[0-9])", "", raw_node_id)
            # Not any "#" link: Bike-Forum's first one jumps to the post being replied to.
            anchor = node.select_one("a.permalink, a[data-post-url]")
            fallback_post_url = f"{url}#{raw_node_id or f'post-{post_id or index + 1}'}"
            post_url = _absolute(url, str(anchor.get("href", ""))) if anchor else ""
            # A link written inside a post must not become its attribution URL.
            if not post_url or not _same_origin(url, post_url):
                post_url = fallback_post_url
            author_node = node.select_one(
                "[data-author], .author, .username, .user, a.userTooltips, "
                ".post-user-bar a[href*='/profil/u/']"
            )
            author = _text(author_node)
            author_id = (
                str(
                    author_node.get("data-author-id", "")
                    or author_node.get("data-username-canonical", "")
                )
                if author_node
                else ""
            )
            author_url_node = (
                author_node
                if author_node and author_node.name == "a" and author_node.get("href")
                else author_node.select_one("a[href]")
                if author_node
                else None
            )
            author_url = (
                _absolute(url, str(author_url_node.get("href", ""))) if author_url_node else ""
            )
            if author_url and not _same_origin(url, author_url):
                author_url = ""
            time_node = node.select_one("time[datetime], time, [data-posted-at], .post-date")
            posted_value = str(time_node.get("datetime", "")) if time_node else ""
            posted_value = posted_value or (
                str(time_node.get("data-posted-at", "")) if time_node else ""
            )
            if not posted_value and time_node is not None and time_node.name != "time":
                posted_value = _text(time_node)
            content_node = node.select_one(
                "[data-post-content], .post-content, .post-text, .content, .message, .comment-text"
            )
            content = _text(content_node or node)
            links = _post_source_urls(url, node)
            posts.append(
                ParsedPost(
                    url=post_url,
                    external_id=post_id,
                    author=author,
                    author_external_id=author_id,
                    author_url=author_url,
                    posted_at=_posted_at(posted_value),
                    content=content,
                    source_urls=tuple(dict.fromkeys(links)),
                )
            )
        next_node = soup.select_one("a[rel='next'], .pagination a.next, a.next") or next(
            (
                anchor
                for anchor in soup.select(".pagination a[href]")
                if _text(anchor) in {"Další", "»", "›"}
            ),
            None,
        )
        next_url = _absolute(url, str(next_node.get("href", ""))) if next_node else ""
        thread_links = tuple(
            _absolute(url, str(anchor.get("href", ""))).split("#", 1)[0]
            for anchor in soup.select(
                "a.thread-link, a[data-thread-link], a[href*='/thread/'], "
                "a[href*='/t/'], li.clearfix span.title a[href*='/forum/'], "
                "li.clearfix a[href*='/forum/'], td a[href*='/forum/']"
            )
            if _absolute(url, str(anchor.get("href", "")))
        )
        current_path = urlparse(url).path.rstrip("/")
        thread_links = tuple(
            link
            for link in thread_links
            if _same_origin(url, link)
            and urlparse(link).path.rstrip("/") != current_path
            and _is_thread_url(link)
        )
        # The listing writes today's replies as "dnes 17:35".
        today = f"{timezone.now().astimezone(FORUM_TIMEZONE):%d.%m.%Y}"
        thread_activity = tuple(
            (_absolute(url, str(anchor.get("href", ""))).split("#", 1)[0], active_at)
            for anchor in soup.select("a.last-post-link[href*='/forum/']")
            if (active_at := _posted_at(_text(anchor).replace("dnes", today))) is not None
        )
        listing_links = tuple(
            link
            for link in (
                _absolute(url, str(anchor.get("href", ""))).split("#", 1)[0]
                for anchor in soup.select("a[href*='/forum/kategorie/']")
            )
            if link
            and _same_origin(url, link)
            and _is_listing_url(link)
            and urlparse(link).path.rstrip("/") != current_path
        )
        return ParsedThread(
            url=url,
            title=title,
            external_id=external_id,
            locality=locality,
            posts=tuple(posts),
            next_url=next_url,
            thread_urls=tuple(dict.fromkeys(thread_links)),
            listing_urls=tuple(dict.fromkeys(listing_links)),
            thread_activity=thread_activity,
            page_kind=(
                PageKind.THREAD if posts or thread_node or _is_thread_url(url) else PageKind.LISTING
            ),
        )

    def _parse_mtbiker(self, soup: Any, url: str) -> ParsedThread:
        """A thread Bike-Forum moved to mtbiker.cz: posts, collapsed replies and the next page.

        A replies URL returns a bare fragment (the post and all its replies) without a title;
        its posts belong to the thread, whose title is kept.
        """

        thread_url = _mtbiker_thread_url(url)
        replies_page = _is_mtbiker_replies(url)
        title = "" if replies_page else _text(soup.select_one("h1")) or _text(soup.title)
        if not title and not replies_page:
            raise CrawlError(f"No thread title found in {url}")
        match = _MTBIKER_THREAD_PATH.fullmatch(urlparse(thread_url).path.rstrip("/"))
        external_id = f"mtbiker:{match.group(1)}" if match else ""
        posts: list[ParsedPost] = []

        def add_post(node: Any, content_node: Any, date_node: Any) -> None:
            post_id = str(node.get("data-id", ""))
            post_url = _absolute(url, str(node.get("data-url", "")))
            if not post_url or not _same_origin(url, post_url):
                post_url = f"{thread_url}#post{post_id}"
            author_node = node.select_one("a.link-user")
            author_url = _absolute(url, str(author_node.get("href", ""))) if author_node else ""
            if author_url and not _same_origin(url, author_url):
                author_url = ""
            posts.append(
                ParsedPost(
                    url=post_url,
                    external_id=post_id,
                    author=_text(author_node),
                    author_external_id=str(author_node.get("data-id", "")) if author_node else "",
                    author_url=author_url,
                    posted_at=_mtbiker_posted_at(_text(date_node)),
                    content=_text(content_node),
                    source_urls=_post_source_urls(url, content_node or node),
                )
            )

        # The thread's opening post sits above the replies in its own block.
        opening = soup.select_one("div.topic-detail[data-id]")
        if opening is not None:
            add_post(
                opening,
                opening.select_one(".topic-content-inner") or opening.select_one(".topic-content"),
                opening.select_one(".topic-top .text-small-xs"),
            )
        reply_urls: list[str] = []
        for node in soup.select("div.forum-comments-item[data-id]"):
            add_post(
                node,
                node.select_one(".js-comment-content-wrap")
                or node.select_one(".forum-comments-item-body"),
                node.select_one(".forum-comments-item-date"),
            )
            replies_url = _mtbiker_collapsed_replies(soup, node, url)
            if replies_url:
                reply_urls.append(replies_url)
        next_node = next(
            (
                anchor
                for anchor in soup.select(".forum-pagination a[href]")
                if _text(anchor) == "Další strana"
            ),
            None,
        )
        next_url = ""
        if next_node is not None:
            candidate = _absolute(url, str(next_node.get("href", ""))).split("#", 1)[0]
            candidate = candidate.removesuffix("?")
            if _same_origin(url, candidate) and _is_thread_url(candidate):
                next_url = candidate
        return ParsedThread(
            url=thread_url,
            title=title,
            external_id=external_id,
            posts=tuple(posts),
            next_url=next_url,
            reply_urls=tuple(dict.fromkeys(reply_urls)),
            page_kind=PageKind.THREAD,
        )


def _mtbiker_collapsed_replies(soup: Any, node: Any, url: str) -> str:
    """The URL that loads a post's replies, when the page shows them only as a count."""

    expander = node.select_one("a.js-expand-replies[href]")
    if expander is None:
        return ""
    count = re.match(r"\s*([0-9]+)", _text(expander.select_one(".js-replies-count") or expander))
    if not count or int(count.group(1)) == 0:
        return ""
    container = soup.find(id=f"replies{node.get('data-id', '')}")
    if container is not None and container.select_one(".forum-comments-item"):
        return ""  # already on the page
    candidate = _absolute(url, str(expander.get("href", ""))).split("#", 1)[0]
    candidate = candidate.split("?", 1)[0]
    if _same_origin(url, candidate) and _is_mtbiker_replies(candidate):
        return candidate
    return ""


class LxmlBikeForumParser(BeautifulSoupBikeForumParser):
    """Parser variant that validates malformed input with lxml first."""

    def parse(self, body: str, url: str) -> ParsedThread:
        try:
            lxml_html.fromstring(body)
        except (ValueError, TypeError, etree.ParserError) as exc:
            raise CrawlError(f"Malformed HTML at {url}: {exc}") from exc
        return super().parse(body, url)


def _bounded_http_response(
    client: httpx.Client, url: str, *, headers: dict[str, str], max_bytes: int
) -> httpx.Response:
    """Read an origin response without buffering beyond the parser budget."""

    with client.stream("GET", url, headers=headers) as streamed:
        content_length = streamed.headers.get("content-length")
        try:
            declared_length = int(content_length) if content_length else None
        except ValueError:
            declared_length = None
        if declared_length is not None and declared_length > max_bytes:
            raise CrawlError(f"BikeForum page exceeds the {max_bytes}-byte limit")
        chunks: list[bytes] = []
        size = 0
        for chunk in streamed.iter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise CrawlError(f"BikeForum page exceeds the {max_bytes}-byte limit")
            chunks.append(chunk)
        # iter_bytes() already decoded the body; with Content-Encoding kept, httpx
        # would decode it again and fail on every compressed response.
        decoded_headers = [
            (name, value)
            for name, value in streamed.headers.multi_items()
            if name.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
        ]
        return httpx.Response(
            streamed.status_code,
            headers=decoded_headers,
            content=b"".join(chunks),
            request=streamed.request,
        )


class PageFetcher(ABC):
    def close(self) -> None:  # noqa: B027
        """Release network resources; injectable test fetchers need no-op cleanup."""
        return None

    @abstractmethod
    def fetch(self, url: str) -> FetchedPage:
        raise NotImplementedError


class HttpxPageFetcher(PageFetcher):
    """httpx fetcher with robots, cache validators, safe redirects and backoff."""

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        timeout: float | None = None,
        rate_limit: float | None = None,
        retries: int | None = None,
        backoff: float | None = None,
        cache_ttl: float | None = None,
        max_bytes: int | None = None,
        client: httpx.Client | None = None,
        host_rate_limits: dict[str, float] | None = None,
    ) -> None:
        self.user_agent = user_agent or getattr(
            settings,
            "BIKEFORUM_USER_AGENT",
            "BikeMapyBot/1.0 (+https://github.com/diamond447/BikeMapy)",
        )
        self.timeout = (
            timeout if timeout is not None else float(getattr(settings, "BIKEFORUM_TIMEOUT", 15))
        )
        self.rate_limit = (
            rate_limit
            if rate_limit is not None
            else float(getattr(settings, "BIKEFORUM_RATE_LIMIT", 2))
        )
        self.retries = (
            retries if retries is not None else int(getattr(settings, "BIKEFORUM_RETRIES", 2))
        )
        self.backoff = (
            backoff if backoff is not None else float(getattr(settings, "BIKEFORUM_BACKOFF", 1))
        )
        self.cache_ttl = (
            cache_ttl
            if cache_ttl is not None
            else float(getattr(settings, "BIKEFORUM_CACHE_TTL", 3600))
        )
        self.max_bytes = max(
            1,
            int(
                max_bytes
                if max_bytes is not None
                else getattr(settings, "BIKEFORUM_MAX_BYTES", 10 * 1024 * 1024)
            ),
        )
        # Slower pacing for some hosts (mtbiker.cz throttles), on top of rate_limit.
        self.host_rate_limits = dict(
            host_rate_limits
            if host_rate_limits is not None
            else getattr(settings, "BIKEFORUM_HOST_RATE_LIMITS", {})
        )
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._client = client or httpx.Client(follow_redirects=False, timeout=self.timeout)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> HttpxPageFetcher:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _wait(self, url: str) -> None:
        host = (urlparse(url).hostname or "").lower()
        interval = max(self.rate_limit, float(self.host_rate_limits.get(host, 0)))
        delay = interval - (time.monotonic() - self._last_request.get(host, 0.0))
        if delay > 0:
            time.sleep(delay)
        self._last_request[host] = time.monotonic()

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float:
        """Exponential backoff, or the server's Retry-After when it asks for longer."""

        delay = float(min(self.backoff * (2**attempt), 30))
        retry_after = response.headers.get("retry-after", "").strip()
        if retry_after.isdigit():
            limit = float(getattr(settings, "BIKEFORUM_RETRY_AFTER_MAX", 120))
            delay = max(delay, min(float(retry_after), limit))
        return delay

    def _robots_for(self, url: str) -> RobotFileParser | None:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        robots_url = f"{origin}/robots.txt"
        try:
            self._wait(robots_url)
            response = _bounded_http_response(
                self._client,
                robots_url,
                headers={"User-Agent": str(self.user_agent)},
                max_bytes=self.max_bytes,
            )
            if response.status_code == 404:
                parser: RobotFileParser | None = None
            elif 300 <= response.status_code < 400:
                parser = RobotFileParser()
                parser.parse(["User-agent: *", "Disallow: /"])
            elif response.is_error:
                parser = RobotFileParser()
                parser.parse(["User-agent: *", "Disallow: /"])
            else:
                parser = RobotFileParser()
                parser.parse(response.text.splitlines())
        except httpx.HTTPError:
            parser = RobotFileParser()
            parser.parse(["User-agent: *", "Disallow: /"])
        self._robots[origin] = parser
        return parser

    def _allowed(self, url: str) -> None:
        self._validate_url(url)
        policy = self._robots_for(url)
        if policy is not None and not policy.can_fetch(str(self.user_agent), url):
            raise RobotsDenied(f"robots.txt disallows {url}")

    @staticmethod
    def _body_is_retained(cached: CrawlResponseCache, now: datetime) -> bool:
        """Return whether the raw body is still inside its fixed retention window."""

        if not cached.body:
            return False
        expiry = cached.body_expires_at
        if expiry is None:
            # Rows created before body_expires_at existed.
            retention = configured_body_retention_seconds()
            expiry = cached.fetched_at + timedelta(seconds=retention)
        return expiry > now

    def _validate_url(self, url: str) -> None:
        _origin, host, port = _configured_origin(url)
        scheme = urlparse(url).scheme
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            if (
                address.is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_reserved
            ):
                raise CrawlError(f"Private or reserved crawl address: {url}")
            return
        if not getattr(settings, "BIKEFORUM_DNS_CHECK", True):
            return
        try:
            addresses = socket.getaddrinfo(
                host,
                port or (443 if scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
            if not addresses:
                raise CrawlError(f"BikeForum origin did not resolve: {url}")
            for address_info in addresses:
                resolved = ipaddress.ip_address(address_info[4][0])
                if (
                    resolved.is_private
                    or resolved.is_loopback
                    or resolved.is_link_local
                    or resolved.is_reserved
                ):
                    raise CrawlError(f"BikeForum origin resolves to a private address: {url}")
        except socket.gaierror as exc:
            raise CrawlError(f"BikeForum origin DNS failed: {url}") from exc

    def fetch(self, url: str) -> FetchedPage:
        self._validate_url(url)
        cached = CrawlResponseCache.objects.filter(url=url).first()
        self._allowed(url)  # robots is always checked, including cache hits
        cache_now = timezone.now()
        if (
            cached
            and self._body_is_retained(cached, cache_now)
            and (cache_now - cached.fetched_at).total_seconds() < self.cache_ttl
        ):
            if len(cached.body.encode("utf-8")) > self.max_bytes:
                raise CrawlError(f"Cached BikeForum page exceeds the {self.max_bytes}-byte limit")
            return FetchedPage(
                url=cached.final_url or url,
                body=cached.body,
                status_code=cached.status_code,
                from_cache=True,
            )
        headers: dict[str, str] = {"User-Agent": str(self.user_agent), "Accept": "text/html"}
        if _is_mtbiker_replies(url):
            # The page script's request: mtbiker.cz answers it with the post and its replies.
            headers["X-Requested-With"] = "XMLHttpRequest"
        if cached and cached.etag:
            headers["If-None-Match"] = cached.etag
        if cached and cached.last_modified:
            headers["If-Modified-Since"] = cached.last_modified
        current = url
        for _redirect in range(4):
            for attempt in range(self.retries + 1):
                try:
                    # Check DNS again before every attempt; it can change.
                    self._validate_url(current)
                    self._wait(current)
                    response = _bounded_http_response(
                        self._client,
                        current,
                        headers=headers,
                        max_bytes=self.max_bytes,
                    )
                    if response.status_code == 304:
                        if cached and self._body_is_retained(cached, timezone.now()):
                            if len(cached.body.encode("utf-8")) > self.max_bytes:
                                raise CrawlError(
                                    f"Cached BikeForum page exceeds the {self.max_bytes}-byte limit"
                                )
                            cached.fetched_at = timezone.now()
                            cached.save(update_fields=["fetched_at"])
                            return FetchedPage(
                                url=cached.final_url or current,
                                body=cached.body,
                                status_code=200,
                                from_cache=True,
                            )
                        # The body was cleared but its validators kept: refetch.
                        if "If-None-Match" in headers or "If-Modified-Since" in headers:
                            headers.pop("If-None-Match", None)
                            headers.pop("If-Modified-Since", None)
                            continue
                        raise CrawlError("BikeForum returned 304 without a retained response body")
                    if response.status_code in {408, 425, 429} or response.status_code >= 500:
                        if attempt < self.retries:
                            time.sleep(self._retry_delay(response, attempt))
                            continue
                    if response.is_error:
                        raise CrawlError(f"HTTP {response.status_code} for {current}")
                    location = response.headers.get("location")
                    if location and response.status_code in {301, 302, 303, 307, 308}:
                        target = urljoin(current, location)
                        # Another configured origin is fine (Bike-Forum moves threads to
                        # mtbiker.cz); its robots.txt and DNS are checked like the first.
                        try:
                            _configured_origin(target)
                        except CrawlError as exc:
                            raise CrawlError(f"Unsafe redirect from {current} to {target}") from exc
                        self._allowed(target)
                        current = target
                        break
                    body = response.content.decode(response.encoding or "utf-8", errors="replace")
                    fetched_at = timezone.now()
                    retention_seconds = configured_body_retention_seconds()
                    CrawlResponseCache.objects.update_or_create(
                        url=url,
                        defaults={
                            "status_code": response.status_code,
                            "final_url": current,
                            "body": body,
                            "etag": response.headers.get("etag", ""),
                            "last_modified": response.headers.get("last-modified", ""),
                            "checksum": hashlib.sha256(response.content).hexdigest(),
                            "fetched_at": fetched_at,
                            "body_expires_at": (
                                fetched_at + timedelta(seconds=retention_seconds) if body else None
                            ),
                        },
                    )
                    return FetchedPage(url=current, body=body, status_code=response.status_code)
                except (httpx.HTTPError, CrawlError) as exc:
                    if isinstance(exc, CrawlError) and not str(exc).startswith("HTTP 5"):
                        raise
                    if attempt >= self.retries:
                        raise CrawlError(str(exc)) from exc
                    time.sleep(min(self.backoff * (2**attempt), 30))
            else:
                continue
            # A redirect ended this retry loop; fetch its target.
            if current != url:
                continue
        raise CrawlError(f"Too many redirects for {url}")


@dataclass
class ImportResult:
    threads: int = 0
    posts: int = 0
    authors: int = 0
    sources: int = 0
    denied: int = 0
    source_ids: set[int] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SourceCheckResult:
    available: bool
    status_code: int | None = None
    error: str = ""


class SourceChecker(ABC):
    def close(self) -> None:  # noqa: B027
        return None

    @abstractmethod
    def check(self, url: str) -> SourceCheckResult:
        raise NotImplementedError


class HttpxSourceChecker(SourceChecker):
    """Conservative, bounded availability check for canonical Mapy URLs."""

    def __init__(
        self,
        *,
        timeout: float | None = None,
        retries: int | None = None,
        backoff: float | None = None,
        rate_limit: float = 1.0,
        max_bytes: int = 2_000_000,
        client: httpx.Client | None = None,
    ) -> None:
        self.timeout = timeout or float(getattr(settings, "BIKEFORUM_TIMEOUT", 15))
        self.retries = (
            retries if retries is not None else int(getattr(settings, "BIKEFORUM_RETRIES", 2))
        )
        self.backoff = (
            backoff if backoff is not None else float(getattr(settings, "BIKEFORUM_BACKOFF", 1))
        )
        self.rate_limit = rate_limit
        self.max_bytes = max_bytes
        self._last_request = 0.0
        self._client = client or httpx.Client(follow_redirects=False, timeout=self.timeout)
        self._owns_client = client is None

    MAX_REDIRECTS = 5

    def check(self, url: str) -> SourceCheckResult:
        """Follow redirects that stay on Mapy hosts (short /s/ links redirect to the map)."""

        current = url
        for _hop in range(self.MAX_REDIRECTS + 1):
            outcome = self._check_once(current)
            if isinstance(outcome, SourceCheckResult):
                return outcome
            current = outcome
        return SourceCheckResult(False, error="too many redirects")

    def _check_once(self, url: str) -> SourceCheckResult | str:
        """One URL: its result, or the redirect target to check next."""

        try:
            parsed = urlparse(url)
        except ValueError:
            return SourceCheckResult(False, error="unsafe or non-canonical Mapy URL")
        if (
            parsed.scheme != "https"
            or not _is_mapy_host(parsed.hostname)
            or "@" in parsed.netloc
            or parsed.port is not None
        ):
            return SourceCheckResult(False, error="unsafe or non-canonical Mapy URL")
        last_status: int | None = None
        for attempt in range(self.retries + 1):
            try:
                infos = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
                if not infos:
                    return SourceCheckResult(False, error="source DNS did not resolve")
                for info in infos:
                    address = ipaddress.ip_address(info[4][0])
                    if (
                        address.is_private
                        or address.is_loopback
                        or address.is_link_local
                        or address.is_reserved
                    ):
                        return SourceCheckResult(
                            False, error="source resolves to a private address"
                        )
            except socket.gaierror as exc:
                return SourceCheckResult(False, error=f"source DNS failed: {exc}")
            delay = self.rate_limit - (time.monotonic() - self._last_request)
            if delay > 0:
                time.sleep(delay)
            self._last_request = time.monotonic()
            try:
                with self._client.stream(
                    "GET",
                    url,
                    headers={
                        "User-Agent": getattr(settings, "BIKEFORUM_USER_AGENT", "BikeMapyBot/1.0")
                    },
                ) as response:
                    last_status = response.status_code
                    location = response.headers.get("location")
                    if location and response.status_code in {301, 302, 303, 307, 308}:
                        # The next hop is validated (Mapy host, HTTPS, public DNS) like this one.
                        return str(urljoin(url, location))
                    if response.status_code >= 500 or response.status_code in {408, 425, 429}:
                        if attempt < self.retries:
                            time.sleep(min(self.backoff * 2**attempt, 30))
                            continue
                    if not 200 <= response.status_code < 300:
                        return SourceCheckResult(
                            False, response.status_code, f"HTTP {response.status_code}"
                        )
                    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                    if content_type and content_type not in {
                        "text/html",
                        "application/octet-stream",
                    }:
                        return SourceCheckResult(
                            False, response.status_code, "unexpected content type"
                        )
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > self.max_bytes:
                            return SourceCheckResult(
                                False, response.status_code, "source response too large"
                            )
                    return SourceCheckResult(True, response.status_code)
            except httpx.HTTPError as exc:
                if attempt < self.retries:
                    time.sleep(min(self.backoff * 2**attempt, 30))
                    continue
                return SourceCheckResult(available=False, status_code=last_status, error=str(exc))
        return SourceCheckResult(False, last_status, "source check retries exhausted")

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


@transaction.atomic
def import_thread(
    thread_data: ParsedThread, *, lease: tuple[str, str] | None = None
) -> ImportResult:
    """Idempotently persist one parsed page and all permitted source links."""

    if lease:
        _assert_lease_locked(*lease)
    result = ImportResult()
    thread = ForumThread.objects.filter(url=thread_data.url).first()
    if thread is None and thread_data.external_id:
        thread = ForumThread.objects.filter(external_id=thread_data.external_id).first()
    thread_created = thread is None
    if thread is None:
        thread = ForumThread.objects.create(
            url=thread_data.url,
            title=thread_data.title,
            external_id=thread_data.external_id,
            locality=thread_data.locality,
        )
    # A page without a title (mtbiker.cz replies) adds posts and leaves the thread as it is.
    if thread_data.title and (
        thread.title != thread_data.title
        or thread.external_id != thread_data.external_id
        or thread.locality != thread_data.locality
    ):
        thread.title, thread.external_id, thread.locality = (
            thread_data.title,
            thread_data.external_id,
            thread_data.locality,
        )
        thread.save(update_fields=["title", "external_id", "locality"])
    result.threads = int(thread_created)
    # Batch the denylist lookup and the authors' last-seen update per page.
    page_source_urls = {url for post_data in thread_data.posts for url in post_data.source_urls}
    denied_source_urls = set(
        SourceDenylistEntry.objects.filter(
            source_url__in=page_source_urls, active=True
        ).values_list("source_url", flat=True)
    )
    seen_author_ids: set[int] = set()
    for post_data in thread_data.posts:
        author = None
        if post_data.author:
            lookup = (
                {"external_id": post_data.author_external_id}
                if post_data.author_external_id
                else {"username": post_data.author}
            )
            author, author_created = ForumAuthor.objects.get_or_create(
                **lookup,
                defaults={"username": post_data.author, "profile_url": post_data.author_url},
            )
            if post_data.author_url and author.profile_url != post_data.author_url:
                author.profile_url = post_data.author_url
                author.save(update_fields=["profile_url"])
            seen_author_ids.add(author.pk)
            result.authors += int(author_created)
        post, post_created = ForumPost.objects.get_or_create(
            url=post_data.url,
            defaults={
                "thread": thread,
                "author": author,
                "external_id": post_data.external_id,
                "posted_at": post_data.posted_at,
                "content_hash": hashlib.sha256(post_data.content.encode()).hexdigest()
                if post_data.content
                else "",
            },
        )
        if post.thread_id != thread.pk:
            result.errors.append(f"Post URL already belongs to another thread: {post.url}")
            continue
        changed: list[str] = []
        for name, value in (
            ("author", author),
            ("external_id", post_data.external_id),
            ("posted_at", post_data.posted_at),
        ):
            if value and getattr(post, name) != value:
                setattr(post, name, value)
                changed.append(name)
        if post_data.content:
            content_hash = hashlib.sha256(post_data.content.encode()).hexdigest()
            if post.content_hash != content_hash:
                post.content_hash = content_hash
                changed.append("content_hash")
        if changed:
            post.save(update_fields=changed)
        result.posts += int(post_created)
        for source_url in post_data.source_urls:
            if source_url in denied_source_urls:
                result.denied += 1
                continue
            if len(source_url) > MAX_SOURCE_URL_LENGTH:
                # One overlong link must not cost the page its other posts and links.
                result.errors.append(f"Mapy link longer than {MAX_SOURCE_URL_LENGTH} characters")
                continue
            source = RouteSource.objects.select_related("route").filter(mapy_url=source_url).first()
            if source is None:
                route = Route.objects.create(lifecycle=RouteLifecycle.PUBLISHED)
                route_created = True
            else:
                route = source.route
                route_created = False
            if route_created or not route.thread_title:
                apply_generated_title(
                    route,
                    TitleContext(
                        thread_title=thread.title,
                        author=post_data.author,
                        post_date=post_data.posted_at,
                        route_id=route.id,
                    ),
                )
            try:
                source, source_created = register_source(
                    route=route, post=post, mapy_url=source_url
                )
                result.source_ids.add(source.pk)
                result.sources += int(source_created)
            except SourceDeniedError:
                result.denied += 1
                if route_created and not route.sources.exists():
                    route.delete()
            except ValidationError as exc:
                result.errors.append(f"Could not attach source {source_url}: {exc}")
                if route_created and not route.sources.exists():
                    route.delete()
    if seen_author_ids:
        ForumAuthor.objects.filter(pk__in=seen_author_ids).update(last_seen_at=timezone.now())
    thread.last_crawled_at = timezone.now()
    thread.save(update_fields=["last_crawled_at"])
    return result


class CrawlBusy(CrawlError):
    """Another worker currently owns the requested crawl stream lease."""


def _enqueue(task: CrawlTask, urls: list[str]) -> None:
    for url in urls:
        if not url:
            continue
        # Keep the frontier on the configured origins.
        _configured_origin(url)
        host = urlparse(url).hostname or ""
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
        ):
            raise CrawlError(f"Private or reserved frontier address: {url}")
        CrawlPageWork.objects.get_or_create(task=task, url=url)


# How far back the first incremental crawl of a stream looks.
INCREMENTAL_FIRST_WINDOW = timedelta(days=14)


def _incremental_since(task: CrawlTask) -> datetime:
    """When the previous incremental crawl read the listing; older activity it has seen."""

    previous = (
        CrawlTask.objects.filter(
            stream=task.stream,
            pk__lt=task.pk,
            frontier__url=task.start_url,
            frontier__status=CrawlPageStatus.SUCCEEDED,
        )
        .order_by("-pk")
        .first()
    )
    if previous is None:
        return task.created_at - INCREMENTAL_FIRST_WINDOW
    # The listing shows whole minutes, and its clock is not ours.
    return previous.created_at - timedelta(minutes=10)


def _failed_in_previous_crawl(task: CrawlTask) -> list[str]:
    """Pages that used up their attempts in the previous crawl, for one more crawl.

    A short outage can cost a page all its attempts, and its thread is not listed as changed
    again. A page that failed in an earlier crawl too is gone for good.
    """

    earlier = CrawlTask.objects.filter(stream=task.stream, pk__lt=task.pk).order_by("-pk")
    failed = CrawlPageWork.objects.filter(status=CrawlPageStatus.EXHAUSTED)
    return list(
        failed.filter(task=earlier.first())
        .exclude(url__in=failed.filter(task__in=earlier[1:]).values("url"))
        .order_by("pk")
        .values_list("url", flat=True)
    )


def _incremental_listing_urls(parsed: ParsedThread, since: datetime) -> list[str]:
    """Threads of the activity listing with new replies, and its next page while it has any.

    The listing holds the whole forum, the latest reply first. Following it to the end would
    take years of daily runs, and only then would a new thread on its first page be noticed.
    """

    activity = dict(parsed.thread_activity)
    urls = [url for url in parsed.thread_urls if url not in activity or activity[url] >= since]
    if parsed.next_url and any(active_at >= since for active_at in activity.values()):
        urls.append(parsed.next_url)
    return urls


def request_thread_import(url: str) -> CrawlTask:
    """Queue one forum thread for import: all its pages and nothing it links to.

    ``import_requested_threads`` reads it; asking again reads the thread again.
    """

    url = url.strip().split("#", 1)[0]
    if url.startswith("https://bike-forum.cz/"):
        url = url.replace("https://", "https://www.", 1)
    if _is_mtbiker(url):
        url = _mtbiker_thread_url(url)
    try:
        _configured_origin(url)
    except CrawlError as exc:
        raise ValidationError("The address is not on Bike-Forum or mtbiker.cz.") from exc
    if not _is_thread_url(url):
        raise ValidationError("The address is not a forum thread.")
    stream = f"thread:{hashlib.sha256(url.encode()).hexdigest()[:16]}"
    waiting = CrawlTask.objects.filter(stream=stream, status=CrawlTaskStatus.PENDING).first()
    return waiting or CrawlTask.objects.create(
        kind=CrawlTask.Kind.THREAD, stream=stream, start_url=url
    )


def import_requested_threads(*, limit: int = 20) -> dict[str, int]:
    """Read the threads the owner asked for; a stopped one continues where it was."""

    waiting = (
        CrawlTask.objects.filter(kind=CrawlTask.Kind.THREAD)
        .filter(
            models.Q(status=CrawlTaskStatus.PENDING)
            | models.Q(status=CrawlTaskStatus.RUNNING, lease_until__lt=timezone.now())
            # More pages than one run reads. One dead Mapy link already makes it "failed".
            | models.Q(
                status__in=[CrawlTaskStatus.PAUSED, CrawlTaskStatus.FAILED],
                frontier__status=CrawlPageStatus.QUEUED,
            )
        )
        .distinct()
    )
    done = failed = 0
    for task in waiting.order_by("pk")[:limit]:
        result = run_crawl(
            start_url=task.start_url,
            max_pages=int(getattr(settings, "BIKEFORUM_MAX_PAGES", 100)),
            kind=task.kind,
            stream=task.stream,
            task_id=task.pk,
        )
        if result["errors"]:
            failed += 1
        else:
            done += 1
    return {"imported": done, "with_errors": failed}


def _claim_page(
    task: CrawlTask, *, lease_until: datetime, max_attempts: int
) -> CrawlPageWork | None:
    now = timezone.now()
    # A worker that died on the last attempt must not earn the page an extra one.
    over_limit = list(
        CrawlPageWork.objects.select_for_update().filter(
            task=task,
            status__in=[CrawlPageStatus.QUEUED, CrawlPageStatus.PROCESSING],
            attempts__gte=max_attempts,
        )
    )
    for item in over_limit:
        item.status = CrawlPageStatus.EXHAUSTED
        item.finished_at = item.finished_at or now
        item.lease_until = None
        item.last_error = item.last_error or "Page retry limit exhausted"
        item.save(update_fields=["status", "finished_at", "lease_until", "last_error"])
    work = None
    # New pages first, so one failing page cannot starve the frontier.
    for query in (
        models.Q(status=CrawlPageStatus.QUEUED, attempts__lt=max_attempts),
        models.Q(
            status=CrawlPageStatus.PROCESSING,
            lease_until__lt=now,
            attempts__lt=max_attempts,
        ),
        models.Q(status=CrawlPageStatus.FAILED, attempts__lt=max_attempts),
    ):
        work = (
            CrawlPageWork.objects.select_for_update()
            .filter(task=task)
            .filter(query)
            .order_by("discovered_at", "pk")
            .first()
        )
        if work is not None:
            break
    if work is None:
        return None
    work.status = CrawlPageStatus.PROCESSING
    work.attempts += 1
    work.started_at = now
    work.lease_until = lease_until
    work.save(update_fields=["status", "attempts", "started_at", "lease_until"])
    return work


def _renew_lease(task_id: int, stream: str, token: str, lease_seconds: int) -> CrawlTask:
    """Renew stream and task leases under the checkpoint lock."""

    with transaction.atomic():
        checkpoint = CrawlCheckpoint.objects.select_for_update().get(stream=stream)
        if checkpoint.lease_token != token:
            raise CrawlBusy(f"Crawl stream {stream} lease was lost")
        task = CrawlTask.objects.select_for_update().get(pk=task_id)
        if task.lease_token != token:
            raise CrawlBusy(f"Crawl stream {stream} lease was lost")
        expiry = timezone.now() + timedelta(seconds=lease_seconds)
        task.lease_until = expiry
        checkpoint.lease_until = expiry
        task.save(update_fields=["lease_until"])
        checkpoint.save(update_fields=["lease_until", "updated_at"])
        return task


def _assert_lease_locked(stream: str, token: str) -> None:
    """Verify a lease while the caller's transaction holds its checkpoint lock."""

    checkpoint = CrawlCheckpoint.objects.select_for_update().get(stream=stream)
    if checkpoint.lease_token != token:
        raise CrawlBusy(f"Crawl stream {stream} lease was lost")


def _assert_lease(stream: str, token: str) -> None:
    with transaction.atomic():
        _assert_lease_locked(stream, token)


def _check_sources(
    source_ids: set[int], checker: SourceChecker, *, lease: tuple[str, str] | None = None
) -> list[str]:
    errors: list[str] = []
    for source in RouteSource.objects.filter(pk__in=source_ids):
        if SourceDenylistEntry.objects.filter(source_url=source.mapy_url, active=True).exists():
            continue
        try:
            result = checker.check(source.mapy_url)
            with transaction.atomic():
                if lease:
                    _assert_lease_locked(*lease)
                source = RouteSource.objects.get(pk=source.pk)
                if result.available:
                    mark_source_available(source, error=result.error)
                else:
                    mark_source_unavailable(source, error=result.error)
                    errors.append(f"{source.mapy_url}: {result.error or 'source unavailable'}")
        except CrawlBusy:
            raise
        except Exception as exc:  # checker failures are isolated per source
            with transaction.atomic():
                if lease:
                    _assert_lease_locked(*lease)
                source = RouteSource.objects.get(pk=source.pk)
                mark_source_unavailable(source, error=str(exc))
                errors.append(f"{source.mapy_url}: {exc}")
    return errors


def run_crawl(
    *,
    start_url: str,
    max_pages: int = 10,
    kind: str = CrawlTask.Kind.INCREMENTAL,
    stream: str | None = None,
    fetcher: PageFetcher | None = None,
    parser: BikeForumParser | None = None,
    source_checker: SourceChecker | None = None,
    task_id: int | None = None,
) -> dict[str, Any]:
    """Run a bounded leased frontier crawl, retaining failed work for retry."""

    max_pages = max(1, min(max_pages, int(getattr(settings, "BIKEFORUM_MAX_PAGES", 100))))
    stream = stream or ("backfill" if kind == CrawlTask.Kind.BACKFILL else "incremental")
    lease_seconds = int(getattr(settings, "BIKEFORUM_LEASE_SECONDS", 600))
    max_attempts = max(1, int(getattr(settings, "BIKEFORUM_PAGE_ATTEMPTS", 3)))
    now = timezone.now()
    token = hashlib.sha256(f"{time.monotonic_ns()}:{start_url}".encode()).hexdigest()[:48]
    with transaction.atomic():
        checkpoint, _ = CrawlCheckpoint.objects.select_for_update().get_or_create(
            stream=stream, defaults={"next_url": start_url}
        )
        if checkpoint.lease_token and checkpoint.lease_until and checkpoint.lease_until > now:
            raise CrawlBusy(f"Crawl stream {stream} is already leased")
        if task_id:
            task = CrawlTask.objects.select_for_update().get(pk=task_id)
        else:
            resumed = (
                CrawlTask.objects.select_for_update()
                .filter(
                    stream=stream,
                    status__in=[
                        CrawlTaskStatus.PAUSED,
                        CrawlTaskStatus.FAILED,
                        CrawlTaskStatus.RUNNING,
                    ],
                )
                .filter(
                    models.Q(frontier__status=CrawlPageStatus.QUEUED)
                    | models.Q(
                        frontier__status=CrawlPageStatus.PROCESSING,
                        frontier__lease_until__lt=now,
                    )
                    | models.Q(
                        frontier__status=CrawlPageStatus.FAILED,
                        frontier__attempts__lt=max_attempts,
                    )
                )
                .order_by("-created_at", "-pk")
                .first()
            )
            if resumed is None:
                task = CrawlTask.objects.create(
                    kind=kind,
                    stream=stream,
                    start_url=start_url,
                    next_url=checkpoint.next_url or start_url,
                    max_pages=max_pages,
                )
            else:
                task = resumed
        if task.status == CrawlTaskStatus.RUNNING and task.lease_until and task.lease_until > now:
            raise CrawlBusy(f"Crawl stream {stream} is already leased")
        task.status, task.started_at, task.attempts = (
            CrawlTaskStatus.RUNNING,
            task.started_at or now,
            task.attempts + 1,
        )
        task.lease_token, task.lease_until, task.last_error = (
            token,
            now + timedelta(seconds=lease_seconds),
            "",
        )
        task.save(
            update_fields=[
                "status",
                "started_at",
                "attempts",
                "lease_token",
                "lease_until",
                "last_error",
            ]
        )
        checkpoint.lease_token = token
        checkpoint.lease_until = now + timedelta(seconds=lease_seconds)
        checkpoint.save(update_fields=["lease_token", "lease_until", "updated_at"])
        _enqueue(task, [checkpoint.next_url or start_url])
        if task.attempts == 1 and task.kind == CrawlTask.Kind.INCREMENTAL:
            _enqueue(task, _failed_in_previous_crawl(task))
    own_fetcher = fetcher is None
    own_checker = source_checker is None
    fetcher = fetcher or HttpxPageFetcher()
    parser = parser or BeautifulSoupBikeForumParser()
    source_checker = source_checker or HttpxSourceChecker()
    total = ImportResult()
    total_extractions_queued = 0
    page_errors: list[str] = []
    try:
        for _ in range(max_pages):
            task = _renew_lease(task.pk, stream, token, lease_seconds)
            with transaction.atomic():
                checkpoint = CrawlCheckpoint.objects.select_for_update().get(stream=stream)
                if checkpoint.lease_token != token:
                    raise CrawlBusy(f"Crawl stream {stream} lease was lost")
                work = _claim_page(
                    task,
                    lease_until=timezone.now() + timedelta(seconds=lease_seconds),
                    max_attempts=max_attempts,
                )
            if work is None:
                break
            try:
                page = fetcher.fetch(work.url)
                parsed = parser.parse(page.body, page.url)
                task = _renew_lease(task.pk, stream, token, lease_seconds)
                page_result = ImportResult()
                if parsed.page_kind == PageKind.THREAD:
                    page_result = import_thread(parsed, lease=(stream, token))
                _renew_lease(task.pk, stream, token, lease_seconds)
                source_errors = (
                    _check_sources(page_result.source_ids, source_checker, lease=(stream, token))
                    if getattr(settings, "BIKEFORUM_CHECK_SOURCES", True)
                    else []
                )
                extraction_dispatch = dispatch_sources(page_result.source_ids)
                total_extractions_queued += extraction_dispatch.get("queued", 0)
                page_errors.extend(page_result.errors + source_errors)
                total.threads += page_result.threads
                total.posts += page_result.posts
                total.authors += page_result.authors
                total.sources += page_result.sources
                total.denied += page_result.denied
                total.source_ids.update(page_result.source_ids)
                with transaction.atomic():
                    checkpoint = CrawlCheckpoint.objects.select_for_update().get(stream=stream)
                    if checkpoint.lease_token != token:
                        raise CrawlBusy(f"Crawl stream {stream} lease was lost") from None
                    work = CrawlPageWork.objects.select_for_update().get(pk=work.pk)
                    (
                        work.status,
                        work.finished_at,
                        work.lease_until,
                        work.status_code,
                        work.last_error,
                    ) = CrawlPageStatus.SUCCEEDED, timezone.now(), None, page.status_code, ""
                    work.save(
                        update_fields=[
                            "status",
                            "finished_at",
                            "lease_until",
                            "status_code",
                            "last_error",
                        ]
                    )
                    task = CrawlTask.objects.select_for_update().get(pk=task.pk)
                    # Only a backfill walks the categories and whole listings; the incremental
                    # crawl takes what changed since the previous one.
                    if task.kind == CrawlTask.Kind.THREAD:
                        discovered = [
                            *([parsed.next_url] if parsed.next_url else []),
                            *parsed.reply_urls,
                        ]
                    elif (
                        task.kind == CrawlTask.Kind.BACKFILL or parsed.page_kind == PageKind.THREAD
                    ):
                        discovered = [
                            *parsed.thread_urls,
                            *(parsed.listing_urls if task.kind == CrawlTask.Kind.BACKFILL else ()),
                            *([parsed.next_url] if parsed.next_url else []),
                            *parsed.reply_urls,
                        ]
                    else:
                        discovered = _incremental_listing_urls(parsed, _incremental_since(task))
                    _enqueue(task, discovered)
                    next_work = (
                        CrawlPageWork.objects.filter(task=task, status=CrawlPageStatus.QUEUED)
                        .order_by("discovered_at", "pk")
                        .first()
                    )
                    checkpoint.next_url = next_work.url if next_work else ""
                    checkpoint.page_number += 1
                    checkpoint.last_successful_at = timezone.now()
                    checkpoint.last_error = ""
                    checkpoint.save(
                        update_fields=[
                            "next_url",
                            "page_number",
                            "last_successful_at",
                            "last_error",
                            "updated_at",
                        ]
                    )
                    task.pages_processed += 1
                    task.items_imported += page_result.posts
                    task.next_url = checkpoint.next_url
                    task.save(update_fields=["pages_processed", "items_imported", "next_url"])
            except Exception as exc:  # mark this item, then continue the frontier
                message = str(exc)
                page_errors.append(message)
                with transaction.atomic():
                    checkpoint = CrawlCheckpoint.objects.select_for_update().get(stream=stream)
                    if checkpoint.lease_token != token:
                        raise CrawlBusy(f"Crawl stream {stream} lease was lost") from None
                    work = CrawlPageWork.objects.select_for_update().get(pk=work.pk)
                    work.status, work.finished_at, work.lease_until, work.last_error = (
                        CrawlPageStatus.EXHAUSTED
                        if work.attempts >= max_attempts
                        else CrawlPageStatus.FAILED,
                        timezone.now(),
                        None,
                        message,
                    )
                    work.save(update_fields=["status", "finished_at", "lease_until", "last_error"])
                    checkpoint.last_error = message
                    checkpoint.save(update_fields=["last_error", "updated_at"])
                    task = CrawlTask.objects.select_for_update().get(pk=task.pk)
                    task.pages_processed += 1
                    task.last_error = message
                    task.save(update_fields=["pages_processed", "last_error"])
    finally:
        if own_fetcher:
            fetcher.close()
        if own_checker:
            source_checker.close()
    with transaction.atomic():
        checkpoint = CrawlCheckpoint.objects.select_for_update().get(stream=stream)
        if checkpoint.lease_token != token:
            raise CrawlBusy(f"Crawl stream {stream} lease was lost")
        task = CrawlTask.objects.select_for_update().get(pk=task.pk)
        remaining = CrawlPageWork.objects.filter(
            task=task, status__in=[CrawlPageStatus.QUEUED, CrawlPageStatus.PROCESSING]
        ).exists()
        persisted_errors = list(
            CrawlPageWork.objects.filter(
                task=task,
                status__in=[CrawlPageStatus.FAILED, CrawlPageStatus.EXHAUSTED],
            )
            .exclude(last_error="")
            .values_list("last_error", flat=True)
        )
        all_errors = page_errors + persisted_errors
        task.status = (
            CrawlTaskStatus.FAILED
            if all_errors
            else CrawlTaskStatus.PAUSED
            if remaining
            else CrawlTaskStatus.COMPLETED
        )
        task.last_error = all_errors[-1] if all_errors else ""
        task.finished_at = timezone.now()
        task.lease_until, task.lease_token = None, ""
        task.save(
            update_fields=["status", "last_error", "finished_at", "lease_until", "lease_token"]
        )
        checkpoint.lease_until, checkpoint.lease_token = None, ""
        checkpoint.save(update_fields=["lease_until", "lease_token", "updated_at"])
        retryable = CrawlPageWork.objects.filter(
            task=task, status=CrawlPageStatus.FAILED, attempts__lt=max_attempts
        ).exists()
        if not remaining and not retryable and checkpoint.next_url:
            # Only a page that failed for good is left. The next run starts a new task from
            # this address, so keeping it would crawl nothing but that page from now on.
            checkpoint.next_url = ""
            checkpoint.save(update_fields=["next_url", "updated_at"])
        if remaining and not checkpoint.next_url:
            pending = (
                CrawlPageWork.objects.filter(task=task, status=CrawlPageStatus.QUEUED)
                .order_by("discovered_at", "pk")
                .first()
            )
            checkpoint.next_url = pending.url if pending else ""
            checkpoint.save(update_fields=["next_url", "updated_at"])
    return {
        "task_id": task.pk,
        "pages": task.pages_processed,
        "threads": total.threads,
        "posts": total.posts,
        "authors": total.authors,
        "sources": total.sources,
        "denied": total.denied,
        "errors": all_errors,
        "next_url": checkpoint.next_url,
        "frontier_remaining": remaining,
        "extractions_queued": total_extractions_queued,
    }
