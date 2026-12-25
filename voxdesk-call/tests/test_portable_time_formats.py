"""``%-I``-style strftime codes crash on Windows; use ``portable_strftime``."""

from __future__ import annotations

import re
from datetime import datetime, time
from pathlib import Path

from app.core.timefmt import portable_strftime

APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def test_no_leading_zero_on_any_platform():
    assert portable_strftime(time(0, 5), "%-I:%M %p") == "12:05 AM"
    assert portable_strftime(time(9, 0), "%-I:%M %p") == "9:00 AM"
    assert portable_strftime(datetime(2026, 3, 3), "%A %B %-d") == "Tuesday March 3"
    assert portable_strftime(time(9, 0), "%-M %%-d") == "0 %-d"


def test_app_never_passes_glibc_only_codes_to_strftime_directly():
    direct = re.compile(r"\.strftime\([^)\n]*%-|\{[\w.]+:[^{}\n]*%-[dmHIMSj]")
    offenders = [
        path.relative_to(APP_ROOT).as_posix()
        for path in sorted(APP_ROOT.rglob("*.py"))
        if path.name != "timefmt.py" and direct.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
