"""Shared test setup."""

import os
from collections.abc import Generator, Iterator
from typing import Any

import pytest
from django.core.cache import caches

# CI sets this in the "Rust read API" job, where a skipped parity or Nginx test
# (binary not built, nginx not installed) would otherwise pass unnoticed.
_REQUIRED_MARKERS = (
    {"rust_parity", "nginx"} if os.environ.get("BIKEMAPY_REQUIRE_RUST_PARITY") == "1" else set()
)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Turn a skip of a required test into a failure."""

    report = yield
    if (
        report.skipped
        and not hasattr(report, "wasxfail")
        and any(item.get_closest_marker(name) for name in _REQUIRED_MARKERS)
    ):
        report.outcome = "failed"
        report.longrepr = (
            f"skipped, but BIKEMAPY_REQUIRE_RUST_PARITY=1 requires it: {report.longrepr}"
        )
    return report


@pytest.fixture(autouse=True)
def _fresh_response_cache() -> Iterator[None]:
    """Rendered API responses are per process; no test may see another's."""

    caches["responses"].clear()
    yield
    caches["responses"].clear()


@pytest.fixture(autouse=True)
def _snapshot_dir(tmp_path_factory: pytest.TempPathFactory, settings: Any) -> None:
    """The route snapshot (run_periodic_tasks builds it too) stays out of the checkout."""

    settings.ROUTE_SNAPSHOT_DIR = tmp_path_factory.mktemp("snapshot")
