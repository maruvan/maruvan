"""The address of a file of a mirror by its path (ADR-0065).

wget names folders and files by the address: ``example.org/news/index.html?p=2``. On Windows it
writes ``+`` before the port and ``@`` before the query. With ``-E`` a page that has another name
gets ``.html`` after it. An address made of a path is a guess: nobody wrote the scheme down.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import quote

INDEX = "index.html"
_PROGRAM = re.compile(r"\.(?:php\d?|aspx?|jspx?|cgi|cfm|do|pl|py)$", re.IGNORECASE)
"""How a page ends that a program makes: HTML has another ending only with ``-E``."""
_WINDOWS_QUERY = re.compile(r"([^@]*)@([^@=]+=.*)")
_IN_PATH = "%!$&'()*+,;=:@~"
_IN_QUERY = _IN_PATH + "/?"


def address_of(host: str, path: Sequence[str], scheme: str = "http") -> str:
    """``host``: the name of the folder; ``path``: the names below it, the last is the file."""
    *folders, name = path
    name, query = _with_query(name)
    if name == INDEX:
        name = ""
    elif query is None and _PROGRAM.search(name.removesuffix(".html")):
        name = name.removesuffix(".html")
    place = "/".join(quote(part, safe=_IN_PATH) for part in (*folders, name))
    found = f"{scheme}://{_host(host)}/{place}"
    return found if query is None else f"{found}?{quote(query, safe=_IN_QUERY)}"


def _with_query(name: str) -> tuple[str, str | None]:
    before, mark, query = name.partition("?")
    if not mark:
        windows = _WINDOWS_QUERY.fullmatch(name)
        if windows is None:
            return name, None
        before, query = windows[1], windows[2]
    return before, query.removesuffix(".html")


def _host(folder: str) -> str:
    name, _, port = folder.replace("+", ":").partition(":")
    try:
        name = name.encode("idna").decode("ascii")
    except UnicodeError:
        name = quote(name)
    return f"{name}:{port}" if port else name


__all__ = ["address_of"]
