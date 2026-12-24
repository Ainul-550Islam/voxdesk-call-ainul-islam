#!/usr/bin/env python3
"""Report declared gaps in app/ that lack an exact reviewed record.

Run from any directory::

    python scripts/scan_declared_gaps.py --root .

The default limitation document is docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md;
the default allowlist is scripts/declared_gaps_allowlist.json. A documented
finding is accepted only when one line of the limitation document contains
both ``<!-- declared-gap:SHA256 -->`` and a non-empty explanation outside the
marker. An allowlist entry has ``id`` (the same 64-digit SHA-256) and a
non-empty ``reason``. IDs bind relative path, line number, rule and exact line;
any moved or changed finding therefore requires fresh review. No allowlist or
documentation is modified by the scanner.

Positional ``HTTPException(501, ...)`` is also detected on a single line.
Multiline calls, aliases and other forms can still be missed.

Exit 0 means all matches found by these patterns were explicitly recorded;
exit 1 means one or more matches were unrecorded; exit 2 means the scan or its
inputs were incomplete/invalid. This is not a proof that no other gap exists.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("unsupported_capability", re.compile(r"\bUNSUPPORTED_CAPABILITY\b")),
    ("status_code_501", re.compile(r"\bstatus_code\s*=\s*501\b")),
    ("http_exception_positional_501", re.compile(r"\bHTTPException\s*\(\s*501\b")),
    ("http_501", re.compile(r"\bHTTP_501(?:_[A-Z0-9_]+)?\b")),
    ("not_implemented_error", re.compile(r"\bNotImplementedError\b")),
    ("not_implemented_text", re.compile(r"\bnot\s+implemented\b", re.IGNORECASE)),
)
MARKER = re.compile(r"<!--\s*declared-gap:([0-9a-f]{64})\s*-->")
HEX_ID = re.compile(r"[0-9a-f]{64}\Z")
IGNORED_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


class ScanError(Exception):
    """The result cannot be considered complete."""


def finding_id(path: str, line_number: int, rule: str, text: str) -> str:
    """Return a stable, unambiguous identifier for one matched line and rule."""
    payload = json.dumps(
        [path, line_number, rule, text],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def scan_app(root: Path) -> list[dict[str, Any]]:
    """Scan UTF-8 files under app/, refusing incomplete or symlinked input."""
    root = root.resolve()
    app = root / "app"
    if app.is_symlink() or not app.is_dir():
        raise ScanError("app/ must be a non-symlink directory")
    findings: list[dict[str, Any]] = []

    def on_error(exc: OSError) -> None:
        raise ScanError(f"directory traversal failed: {exc}") from exc

    for current, dirs, files in os.walk(app, followlinks=False, onerror=on_error):
        directory = Path(current)
        for name in dirs:
            if (directory / name).is_symlink():
                raise ScanError(f"symlinked directory is not scanned: {(directory / name).relative_to(root)}")
        dirs[:] = sorted(name for name in dirs if name not in IGNORED_CACHE_DIRS)
        for name in sorted(files):
            path = directory / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ScanError(f"symlinked file is not scanned: {relative}")
            if not path.is_file():
                raise ScanError(f"non-regular entry is not scanned: {relative}")
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise ScanError(f"cannot scan UTF-8 file {relative}: {exc}") from exc
            for number, text in enumerate(content.splitlines(), start=1):
                for rule, pattern in RULES:
                    if pattern.search(text):
                        findings.append({
                            "id": finding_id(relative, number, rule, text),
                            "path": relative,
                            "line": number,
                            "rule": rule,
                            "text": text.strip(),
                        })
    return findings


def documented_ids(path: Path) -> set[str]:
    """Read reviewed, explained markers from the limitations document."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ScanError(f"cannot read limitations document {path}: {exc}") from exc
    result: set[str] = set()
    for number, line in enumerate(text.splitlines(), start=1):
        markers = list(MARKER.finditer(line))
        if "declared-gap:" in MARKER.sub("", line):
            raise ScanError(f"invalid declared-gap marker at limitations line {number}")
        if not markers:
            continue
        explanation = MARKER.sub("", line).strip(" \t-|*")
        if not explanation:
            raise ScanError(f"missing explanation at limitations line {number}")
        for marker in markers:
            result.add(marker.group(1))
    return result


def allowlisted_ids(path: Path) -> set[str]:
    """Read explicit exceptions; missing or malformed allowlists fail closed."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ScanError(f"cannot read valid allowlist {path}: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {"schema", "exceptions"}:
        raise ScanError("allowlist must contain exactly schema and exceptions")
    if type(data["schema"]) is not int or data["schema"] != 1 or not isinstance(data["exceptions"], list):
        raise ScanError("allowlist schema must be 1 and exceptions must be a list")
    result: set[str] = set()
    for index, entry in enumerate(data["exceptions"]):
        if not isinstance(entry, dict) or set(entry) != {"id", "reason"}:
            raise ScanError(f"invalid allowlist entry {index}")
        identifier, reason = entry["id"], entry["reason"]
        if not isinstance(identifier, str) or not HEX_ID.fullmatch(identifier):
            raise ScanError(f"invalid allowlist id at entry {index}")
        if not isinstance(reason, str) or not reason.strip():
            raise ScanError(f"empty allowlist reason at entry {index}")
        if identifier in result:
            raise ScanError(f"duplicate allowlist id at entry {index}")
        result.add(identifier)
    return result


def collect_report(root: Path, limitations: Path, allowlist: Path) -> dict[str, Any]:
    """Scan and classify; callers decide whether unlisted matches block their work.

    This reports source text for local review. Never publish it wholesale: source
    lines may contain secrets. Invalid or unreadable input raises ScanError.
    """
    documented = documented_ids(limitations)
    allowed = allowlisted_ids(allowlist)
    findings = scan_app(root)
    for item in findings:
        identifier = item["id"]
        item["disposition"] = (
            "documented" if identifier in documented
            else "allowlisted" if identifier in allowed
            else "unlisted"
        )
    unlisted = sum(item["disposition"] == "unlisted" for item in findings)
    return {"ok": unlisted == 0, "complete": True,
            "scope": "line-based patterns in UTF-8 files under app/; multiline calls and aliases may be missed; not a complete gap audit",
            "findings_count": len(findings), "unlisted_count": unlisted,
            "findings": findings}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--limitations", type=Path, help="override limitations document")
    parser.add_argument("--allowlist", type=Path, help="override JSON allowlist")
    parser.add_argument("--include-source", action="store_true", help="include matched source lines; may expose secrets")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    limitations = args.limitations or root / "docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md"
    allowlist = args.allowlist or root / "scripts/declared_gaps_allowlist.json"
    try:
        report = collect_report(root, limitations, allowlist)
    except ScanError as exc:
        print(json.dumps({"ok": False, "complete": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    if not args.include_source:
        for finding in report["findings"]:
            finding.pop("text", None)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] else 1



if __name__ == "__main__":
    import sys as _console

    _console.stdout.reconfigure(encoding="utf-8")
    _console.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
