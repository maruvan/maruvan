"""Addresses of this computer and of the network around it (FR-CRW-02).

A page of a public site can name an image at ``http://127.0.0.1:8080/`` or
``http://192.168.1.1/``: the capture would ask a program or a device of the user and keep
the answer, and captures are published.
"""

from __future__ import annotations

import ipaddress
import socket
from contextlib import suppress
from functools import lru_cache

INTERNAL = tuple(
    ipaddress.ip_network(network)
    for network in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)
"""Not ``is_private`` of :mod:`ipaddress`: it has 198.18.0.0/15 too, and VPN clients give
addresses of that network to public sites."""


def is_internal(address: str) -> bool:
    """The IP address is one of this computer or of the network around it."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip.version == network.version and ip in network for network in INTERNAL)


@lru_cache(maxsize=4096)
def names_internal(host: str) -> bool:
    """The host of a URL is ``localhost`` or such an address, as it is written there.

    A name of the local network is not known here: only a connection shows its address.
    """
    name = host.strip("[]").rstrip(".").lower()
    if name == "localhost" or name.endswith(".localhost"):
        return True
    with suppress(OSError, ValueError):
        # the system also takes 127.1, 0x7f000001 and 2130706433 for 127.0.0.1
        name = socket.inet_ntoa(socket.inet_aton(name))
    return is_internal(name)
