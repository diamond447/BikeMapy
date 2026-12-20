"""Rendered JSON of public route reads, reused until the catalogue changes.

Rendering a viewport (up to a megabyte of geometry) costs more than finding it, so
anonymous responses are kept as compressed JSON per process, keyed by host, path,
query and the catalogue's cache epochs. A change to public routes advances an epoch
and so misses every older entry; the TTL bounds staleness where epochs are per
process (the local-memory cache).
"""

# mypy: disable-error-code="import-untyped"

from __future__ import annotations

import hashlib
import zlib
from collections.abc import Callable
from functools import wraps
from typing import Any

from django.conf import settings
from django.core.cache import caches
from django.http import HttpResponse
from rest_framework.renderers import JSONRenderer
from rest_framework.request import Request
from rest_framework.response import Response

from apps.catalogue.spatial import catalogue_cache_version

CACHE_ALIAS = "responses"


def _cache_key(request: Request) -> str:
    query = sorted((name, value) for name, values in request.GET.lists() for value in values)
    raw = repr((request.get_host(), request.path, query, catalogue_cache_version()))
    return "bikemapy:response:" + hashlib.sha256(raw.encode()).hexdigest()


def _not_modified(request: Request, etag: str) -> bool:
    candidates = request.headers.get("If-None-Match", "").split(",")
    return etag in {value.strip().removeprefix("W/") for value in candidates}


def _public_json(method: Callable[..., Any], *, store: bool) -> Callable[..., Any]:
    @wraps(method)
    def wrapper(view: Any, request: Request, *args: Any, **kwargs: Any) -> Any:
        ttl = int(getattr(settings, "PUBLIC_RESPONSE_CACHE_TTL", 300))
        cache = caches[CACHE_ALIAS]
        anonymous = not request.user.is_authenticated
        key = _cache_key(request) if store and ttl > 0 and anonymous else None
        entry = cache.get(key) if key else None
        if entry is None:
            response = method(view, request, *args, **kwargs)
            if not isinstance(response, Response) or response.status_code != 200:
                return response
            body = JSONRenderer().render(response.data)
            etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
            entry = (zlib.compress(body, 1), etag)
            if key:
                cache.set(key, entry, ttl)
        packed, etag = entry
        max_age = int(getattr(settings, "SPATIAL_HTTP_MAX_AGE", 60))
        headers = {"ETag": etag, "Cache-Control": f"public, max-age={max_age}"}
        if _not_modified(request, etag):
            return HttpResponse(status=304, headers=headers)
        return HttpResponse(
            zlib.decompress(packed), content_type="application/json", headers=headers
        )

    return wrapper


def cached_public_json(method: Callable[..., Any]) -> Callable[..., Any]:
    """Serve a GET from rendered JSON when an anonymous client asked the same before."""

    return _public_json(method, store=True)


def public_json(method: Callable[..., Any]) -> Callable[..., Any]:
    """The headers of `cached_public_json` (public max-age, ETag, 304) without the store.

    For reads with fields no cache epoch follows (a review, descriptions, variants):
    they are rendered every time, and only HTTP caches keep them, for the max-age.
    """

    return _public_json(method, store=False)
