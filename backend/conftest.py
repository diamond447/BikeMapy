"""Shared test setup."""

from collections.abc import Iterator

import pytest
from django.core.cache import caches


@pytest.fixture(autouse=True)
def _fresh_response_cache() -> Iterator[None]:
    """Rendered API responses are per process; no test may see another's."""

    caches["responses"].clear()
    yield
    caches["responses"].clear()
