"""Host names credentials are bound to: ``portal.example.org`` or ``*.example.org``."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .errors import UsageError

HOST_RE = re.compile(
    r"^(\*\.)?[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*$"
)


def check_host(host: str) -> str:
    """A host name or ``*.domain`` a credential is bound to: no scheme, port or path."""
    value = host.strip().lower().rstrip(".")
    if not HOST_RE.match(value):
        raise UsageError(
            f"{host!r} is not a host name: give names such as portal.example.org or *.example.org"
        )
    return value


def ascii_host(host: str) -> str:
    """A host name as it is compared: lower case, international names in punycode."""
    value = host.strip().rstrip(".").lower()
    try:
        return value.encode("idna").decode("ascii")
    except UnicodeError:
        return value


def host_allowed(host: str, allowed: Iterable[str]) -> bool:
    """``host`` is one of ``allowed``; ``*.domain`` is its subdomains, not the domain itself."""
    name = ascii_host(host)
    return any(
        name.endswith(item[1:]) if item.startswith("*.") else name == item for item in allowed
    )


def covers(old: str, new: str) -> bool:
    """Every host that ``new`` names is one that ``old`` names."""
    return old == new or (old.startswith("*.") and new.removeprefix("*.").endswith(old[1:]))
