"""Apply the expiring dependency-audit exceptions in ``.github/audit-exceptions.json``.

``validate`` fails on a malformed or expired entry, ``pip-audit-args`` prints
``--ignore-vuln`` arguments, and ``pnpm`` reads ``pnpm audit --json`` from
stdin and fails on a high or critical advisory without an exception.

``--known`` takes the same tool's report for a pull request's base branch: an
advisory that is already on ``main`` is not the pull request's to fix.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(__file__).resolve().parents[1] / ".github" / "audit-exceptions.json"
BLOCKING_SEVERITIES = frozenset({"high", "critical"})
REQUIRED_FIELDS = ("id", "package", "reason", "expires")


class ExceptionFileError(ValueError):
    """The exception file is malformed or contains an expired exception."""


def load_exceptions(path: Path, *, today: date) -> dict[str, list[dict[str, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {"python", "frontend"}:
        raise ExceptionFileError('the file must be an object with "python" and "frontend" lists')
    result: dict[str, list[dict[str, Any]]] = {}
    for ecosystem in ("python", "frontend"):
        entries = data.get(ecosystem, [])
        if not isinstance(entries, list):
            raise ExceptionFileError(f"{ecosystem} must be a list")
        for entry in entries:
            if not isinstance(entry, dict):
                raise ExceptionFileError(f"{ecosystem} entries must be objects")
            missing = [field for field in REQUIRED_FIELDS if not str(entry.get(field, "")).strip()]
            if missing:
                raise ExceptionFileError(
                    f"{ecosystem} exception {entry.get('id', '?')} lacks {', '.join(missing)}"
                )
            try:
                expires = date.fromisoformat(str(entry["expires"]))
            except ValueError as exc:
                raise ExceptionFileError(
                    f"{ecosystem} exception {entry['id']} has an invalid expiry date"
                ) from exc
            if expires < today:
                raise ExceptionFileError(
                    f"{ecosystem} exception {entry['id']} ({entry['package']}) expired on "
                    f"{expires.isoformat()}; fix the finding or renew the exception with a reason"
                )
        result[ecosystem] = entries
    return result


def pip_audit_args(exceptions: dict[str, list[dict[str, Any]]]) -> list[str]:
    args: list[str] = []
    for entry in exceptions["python"]:
        args.extend(["--ignore-vuln", str(entry["id"])])
    return args


def blocking_pnpm_advisories(
    report: dict[str, Any], exceptions: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    accepted = {str(entry["id"]).upper() for entry in exceptions["frontend"]}
    return [
        advisory
        for advisory in (report.get("advisories") or {}).values()
        if str(advisory.get("severity", "")).lower() in BLOCKING_SEVERITIES
        and not pnpm_identifiers(advisory) & accepted
    ]


def pnpm_identifiers(advisory: dict[str, Any]) -> set[str]:
    return {
        str(advisory.get("github_advisory_id", "")).upper(),
        *(str(cve).upper() for cve in advisory.get("cves") or []),
    }


def add_known(exceptions: dict[str, list[dict[str, Any]]], report: dict[str, Any]) -> None:
    """Accept what the base branch's pnpm or pip-audit report already lists."""
    for advisory in (report.get("advisories") or {}).values():
        exceptions["frontend"].extend(
            {"id": known} for known in pnpm_identifiers(advisory) if known
        )
    for dependency in report.get("dependencies") or []:
        exceptions["python"].extend({"id": vuln["id"]} for vuln in dependency.get("vulns") or [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("validate", "pip-audit-args", "pnpm"))
    parser.add_argument("--file", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--known", type=Path, help="the base branch's audit report")
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)
    try:
        exceptions = load_exceptions(args.file, today=args.today)
        if args.known:
            add_known(exceptions, json.loads(args.known.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ExceptionFileError) as exc:
        print(f"audit exceptions: {exc}", file=sys.stderr)
        return 1
    if args.command == "validate":
        return 0
    if args.command == "pip-audit-args":
        print(" ".join(pip_audit_args(exceptions)))
        return 0
    report = json.load(sys.stdin)
    if "advisories" not in report:
        # A registry error is a JSON reply too, and it is not a clean audit.
        print(f"pnpm audit did not run: {report.get('error', report)}", file=sys.stderr)
        return 1
    blocking = blocking_pnpm_advisories(report, exceptions)
    for advisory in blocking:
        print(
            f"{advisory.get('severity')}: {advisory.get('module_name')} "
            f"{advisory.get('github_advisory_id')} {advisory.get('title', '')} "
            f"{advisory.get('url', '')}",
            file=sys.stderr,
        )
    vulnerabilities = (report.get("metadata") or {}).get("vulnerabilities", {})
    print(f"pnpm audit: {vulnerabilities}; blocking without an exception: {len(blocking)}")
    return 1 if blocking else 0


if __name__ == "__main__":
    raise SystemExit(main())
