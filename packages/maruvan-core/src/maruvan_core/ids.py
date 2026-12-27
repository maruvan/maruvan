"""Identifiers: ULID with a type prefix, for example ``prj_01JDW8Z3K4Q9M2V7N5T6R1Y0XB``."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from typing import Literal

IdPrefix = Literal["prj", "cap", "ent", "job", "cnd", "ann", "ntf"]

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CAPTURE_ID = re.compile(r"-(cap_[0-9A-HJKMNP-TV-Z]{26})$")
"""The capture id at the end of the folder name of a finished capture."""


def is_capture_id(value: object) -> bool:
    return isinstance(value, str) and CAPTURE_ID.fullmatch(f"-{value}") is not None


_lock = threading.Lock()
_last = 0
"""The last ULID of this process, as a number."""


def new_ulid(timestamp_ms: int | None = None) -> str:
    """Return a 26-character ULID: 48-bit millisecond time and 80 random bits. Those that one
    process makes in the same millisecond are in their order too, as the ULID standard has it:
    lists are sorted by them."""
    global _last
    ts = int(time.time() * 1000) if timestamp_ms is None else timestamp_ms
    value = (ts << 80) | int.from_bytes(os.urandom(10), "big")
    with _lock:
        if _last >> 80 == ts and value <= _last:
            value = _last + 1
        _last = value
    return _base32(value)


def new_id(prefix: IdPrefix) -> str:
    return f"{prefix}_{new_ulid()}"


def entity_id(capture_id: str, kind: str, native_id: str, nth: int = 0) -> str:
    """An ``ent_`` id made from the identity of an entity: the same record of the same
    capture always gets the same id (FR-ENT-03). ``nth`` tells entities apart that share
    their ``native_id``, such as two copies of a message."""
    identity = f"{capture_id}\0{kind}\0{native_id}" + (f"\0{nth}" if nth else "")
    digest = hashlib.sha256(identity.encode("utf-8", "surrogatepass")).digest()
    return "ent_" + _base32(int.from_bytes(digest[:16], "big"))  # 128 bits, as a ULID


def _base32(value: int) -> str:
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))
