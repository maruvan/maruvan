"""HTTP settings of a ``network`` section, shared by captures and detection (FR-DET-17).

A capture and the detection of its link go through the same proxy, with the same
User-Agent, CA bundle, headers, fixed addresses and local address, and keep the same
per-host rate.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from .describe import DEFAULTS
from .errors import UsageError
from .units import parse_duration
from .warc import MASKED_HEADERS

PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})


def check_proxy(value: str) -> str:
    """A proxy URL as given; a usage error for anything else (FR-NET-01)."""
    parts = urlsplit(value.strip())
    if parts.scheme.lower() not in PROXY_SCHEMES or not parts.hostname:
        raise UsageError(
            f"not a proxy URL: {value!r}; give http://, https:// or socks5://HOST:PORT"
        )
    return value.strip()


def extra_headers(network: Mapping[str, Any]) -> dict[str, str]:
    """``network.headers`` without secrets: those come only from credentials (FR-NET-10)."""
    headers = {str(k): str(v) for k, v in (network.get("headers") or {}).items()}
    forbidden = sorted(name for name in headers if name.lower() in MASKED_HEADERS)
    if forbidden:
        raise UsageError(
            f"network.headers must not set {', '.join(forbidden)}: secrets go to credentials"
        )
    return headers


def host_overrides(network: Mapping[str, Any]) -> dict[str, str]:
    """``network.host_overrides``: host name to IP address (FR-NET-12)."""
    overrides = {str(k).lower(): str(v) for k, v in (network.get("host_overrides") or {}).items()}
    for host, address in overrides.items():
        try:
            ipaddress.ip_address(address)
        except ValueError:
            raise UsageError(
                f"network.host_overrides: {address!r} for {host} is not an IP"
            ) from None
    if overrides and network.get("proxy"):
        raise UsageError("network.host_overrides cannot be used with network.proxy")
    return overrides


def local_address(network: Mapping[str, Any]) -> str | None:
    """``network.bind_address`` and ``network.ip_family`` as one local address (FR-NET-13)."""
    family = str(network.get("ip_family") or "auto")
    bind = network.get("bind_address")
    if bind is None:
        return {"ipv4": "0.0.0.0", "ipv6": "::"}.get(family)
    try:
        address = ipaddress.ip_address(str(bind))
    except ValueError:
        raise UsageError(f"network.bind_address: {bind!r} is not an IP address") from None
    if family != "auto" and f"ipv{address.version}" != family:
        raise UsageError(f"network.bind_address {bind} does not match ip_family {family}")
    return str(address)


def request_timeout(network: Mapping[str, Any]) -> httpx.Timeout:
    """``network.timeouts`` for one request, without the limit of a whole answer (FR-NET-09)."""
    timeouts = {**DEFAULTS["timeouts"], **(network.get("timeouts") or {})}
    return httpx.Timeout(
        parse_duration(timeouts["read"]), connect=parse_duration(timeouts["connect"])
    )


def per_host_rps(network: Mapping[str, Any]) -> float:
    """Requests per second to one host (FR-NET-05)."""
    return float(network.get("per_host_rps") or DEFAULTS["per_host_rps"])
