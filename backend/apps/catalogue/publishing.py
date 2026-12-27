"""What the host's deploy/publish-static-catalogue.sh last did, and a way to ask for a run.

The two share a directory: the script keeps ``status.json`` there and starts when a file
``request`` appears. The backend never sees the token of the bucket.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from django.conf import settings

STATUS = "status.json"
REQUEST = "request"


def publication() -> dict[str, Any] | None:
    """The state of the last run, or None where nothing has published the catalogue yet."""

    try:
        status = json.loads((settings.CATALOGUE_PUBLISH_DIR / STATUS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    times = {
        name: datetime.fromtimestamp(status[name], UTC) if status.get(name) else None
        for name in ("started_at", "finished_at", "published_at")
    }
    started, published = times["started_at"], times["published_at"]
    if (settings.CATALOGUE_PUBLISH_DIR / REQUEST).exists():
        state = "requested, starts within a few seconds"
    elif status.get("state") != "running":
        state = str(status.get("state"))
    elif started and published and published >= started:
        state = "online, removing files no route needs any more"
    else:
        state = "running, takes a minute or two"
    return {**status, **times, "state": state, "failed": status.get("state") == "failed"}


def request_publication() -> None:
    """Ask the host to publish now; it removes the file when it starts."""

    (settings.CATALOGUE_PUBLISH_DIR / REQUEST).touch()
