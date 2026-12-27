"""Durations written in project files (``30s``, ``12h``), and sizes as people read them."""

from __future__ import annotations

import re

_DURATION = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(s|m|h|d|w)$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(value: str | float | int) -> float:
    """Seconds of a duration such as ``30s``, ``5m`` or ``12h``; numbers are seconds."""
    if isinstance(value, int | float):
        return float(value)
    match = _DURATION.match(value.strip())
    if match is None:
        raise ValueError(f"not a duration: {value!r} (use 30s, 5m, 12h, 7d, 2w)")
    return float(match.group(1)) * _UNITS[match.group(2)]


def human_bytes(size: int | float) -> str:
    """``1.2 GB``."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1000:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"
