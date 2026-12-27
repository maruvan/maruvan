"""Whether this computer has a network connection (FR-NET-08)."""

from __future__ import annotations

import errno
import ipaddress
import socket
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .project import ProjectFileError, load_project

_NOWHERE = ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1"))
"""Addresses of documentation (RFC 5737, RFC 3849): nobody has them."""
_NO_ROUTE = {
    errno.ENETUNREACH,
    errno.EHOSTUNREACH,
    errno.ENETDOWN,
    errno.EADDRNOTAVAIL,
    errno.EAFNOSUPPORT,
}


def online() -> bool:
    """False when the system has no way out: Wi-Fi is off, no cable. Nothing is sent: a UDP
    socket only asks the system for a route. A network without the Internet behind it counts
    as a connection, and the capture finds out then."""
    for family, address in _NOWHERE:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                probe.connect((address, 9))
            return True
        except OSError as exc:
            if exc.errno not in _NO_ROUTE:
                return True  # it was not allowed to ask: no reason to wait
    return False


def needs_network(options: Mapping[str, Any]) -> bool:
    """Whether the project of a queued job, given by its ``options``, is anywhere but on this
    computer: an import of a file and a site of ``localhost`` run without a connection."""
    try:
        target = load_project(Path(str(options.get("target")))).data.get("target")
    except ProjectFileError:
        return False  # the run says what is wrong with it
    if not isinstance(target, dict) or target.get("path"):
        return False
    host = urlsplit(str(target.get("url") or "")).hostname or ""
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True
