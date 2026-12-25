"""strftime that accepts the "no leading zero" flag (%-d, %-I) on every OS."""
import re
from datetime import date, time


def portable_strftime(value, fmt: str) -> str:
    if not isinstance(value, (date, time)):
        return format(value, fmt)  # keep the object's own __format__

    def strip(match):
        return match.group(1) or str(int(value.strftime("%" + match.group(2))))

    return value.strftime(re.sub(r"(%%)|%-([dmHIMSjyUW])", strip, fmt))
