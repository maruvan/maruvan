"""Session identifiers in URLs, removed during canonicalization (FR-CRW-08).

A parameter counts as a session id only if its value looks like one, as in Heritrix:
``sid`` must be 32 hexadecimal characters, so a short ``sid=5`` of a site stays.
"""

from __future__ import annotations

import re

PATH_SESSION = re.compile(r";jsessionid=[^/?#;]*", re.IGNORECASE)

_RULES: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (re.compile(name, re.IGNORECASE), re.compile(value, re.IGNORECASE))
    for name, value in (
        (r"jsessionid", r".*"),
        (r"phpsessid", r"[0-9a-z,-]{20,}"),
        (r"sid", r"[0-9a-f]{32}"),
        (r"aspsessionid[a-z]{8}", r"[a-z]{24}"),
        (r"cfid", r"[0-9]+"),
        (r"cftoken", r"[0-9a-z-]+"),
        (r"sessionid|oscsid|zenid", r"[0-9a-z,-]{16,}"),
    )
)


def is_session_param(name: str, value: str) -> bool:
    return any(n.fullmatch(name) and v.fullmatch(value) for n, v in _RULES)


def strip_path(path: str) -> str:
    """``/a;jsessionid=XYZ/b`` becomes ``/a/b``."""
    return PATH_SESSION.sub("", path)
