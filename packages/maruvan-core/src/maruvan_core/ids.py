"""Identifiers: ULID with a type prefix, for example ``prj_01JDW8Z3K4Q9M2V7N5T6R1Y0XB``."""

from __future__ import annotations

import os
import time
from typing import Literal

IdPrefix = Literal["prj", "cap", "ent", "job", "cnd", "ann"]

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_ulid(timestamp_ms: int | None = None) -> str:
    """Return a 26-character ULID: 48-bit millisecond time and 80 random bits."""
    ts = int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
    value = (ts << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_id(prefix: IdPrefix) -> str:
    return f"{prefix}_{new_ulid()}"
