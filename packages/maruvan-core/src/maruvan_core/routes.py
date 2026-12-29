"""Addresses that a site keeps after the ``#`` (ADR-0056).

Some sites built with JavaScript have one document for all their pages and name a page in the
fragment: ``/#/about``, ``/#!/news``. Only a browser can open such a page: the fragment never goes
to the server, so a request over HTTP, ``robots.txt`` and the index of a capture know the address
without it.
"""

from __future__ import annotations

from urllib.parse import quote, urldefrag


def route_of(url: str) -> str:
    """The address that a site keeps after the ``#``, as ``/about`` of ``/#/about``; empty when
    there is none: ``#top`` is a place on the page, ``#/`` its beginning."""
    route = url.strip().partition("#")[2]
    if not route.startswith(("/", "!")) or not route.strip("/!"):
        return ""
    return quote(route, safe="%/?&=:;,+$!*'()@~#[]|")


def at_route(url: str, route: str) -> str:
    """``url`` with this route in place of what it has after the ``#``."""
    document = urldefrag(url)[0]
    return f"{document}#{route}" if route else document


__all__ = ["at_route", "route_of"]
