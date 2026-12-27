"""Logging helpers that keep request and report data out."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import traceback
from datetime import UTC, datetime
from typing import Any

_IP_CANDIDATE_PATTERN = re.compile(r"(?<![0-9A-Fa-f:.])[0-9A-Fa-f:.%]+(?![0-9A-Fa-f:.])")
_SECRET_PATTERN = re.compile(
    r"(?i)(\b(?:authorization|cookie|password|secret|token|api[_-]?key)\s*[:=]\s*)"
    r"(?:Bearer\s+)?[^,\s]+"
)

# The innermost calls of a logged exception; middleware fills the outer ones.
MAX_TRACE_FRAMES = 12


def _scrub_text(value: str) -> str:
    value = _SECRET_PATTERN.sub(r"\1[REDACTED]", value)

    def replace_ip(match: re.Match[str]) -> str:
        candidate = match.group(0).rstrip(".")
        try:
            ipaddress.ip_address(candidate.split("%", 1)[0])
        except ValueError:
            return match.group(0)
        return "[REDACTED_IP]"

    return _IP_CANDIDATE_PATTERN.sub(replace_ip, value)


class JsonFormatter(logging.Formatter):
    """Emit one stable JSON object per log record."""

    def format(self, record: logging.LogRecord) -> str:
        message = _scrub_text(record.getMessage())
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        task_name = getattr(record, "task_name", None)
        if task_name:
            payload["task"] = _scrub_text(str(task_name))
        if record.exc_info:
            # The type and where it was raised, never the message or a source line:
            # those can contain request data.
            exception_type, _, trace = record.exc_info
            if exception_type is not None:
                payload["exception"] = exception_type.__name__
                payload["trace"] = [
                    f"{frame.filename}:{frame.lineno} {frame.name}"
                    for frame in traceback.extract_tb(trace)[-MAX_TRACE_FRAMES:]
                ]
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


class PrivacyLogFilter(logging.Filter):
    """Remove secret-like values before formatters or handlers see a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _scrub_text(record.getMessage())
        record.args = ()
        return True
