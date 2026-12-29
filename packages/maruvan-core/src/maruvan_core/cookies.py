"""Cookies of a login from a ``cookies.txt`` file (FR-AUTH-12, ADR-0035).

The file has the Netscape format that browser extensions, curl, wget and yt-dlp share: a line
per cookie with seven fields between tabs. An export usually holds the cookies of every site
the browser knows, so only those of the sites the user names are kept.

:class:`LoginCookieJar` keeps a login apart from the other cookies of a capture. A cookie of
``.example.org`` goes to every subdomain by the rules of cookies, but the user named the sites
that may have it (FR-AUTH-11), and a site often renews the cookies of a login: what a named
site sets goes back only to the named sites too.
"""

from __future__ import annotations

import re
import time
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from http.client import HTTPResponse
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from urllib.parse import unquote, urlsplit

from .errors import UsageError
from .hosts import ascii_host, host_allowed

HEADER = "# Netscape HTTP Cookie File"
HTTP_ONLY = "#HttpOnly_"
"""Prefix of the domain of a cookie that scripts cannot read; not a comment (curl)."""
MAX_EXPIRES = 253_402_300_799
"""The end of the year 9999: exporters write dates that no calendar has."""
_UNSAFE = re.compile(r"[\x00-\x1f\x7f;]")
_ENDS_SESSION = re.compile(
    r"(?:[^:]+:|\w+\.)?(?:(?:user|do)?[-_]?(?:log|sign)[-_]?(?:out|off)|завершение_сеанса)"
    r"(?:\.[a-z]{2,5})?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class StoredCookie:
    """A line of ``cookies.txt``. The value is a secret and is left out of ``repr``."""

    domain: str
    """The site in punycode, without a leading dot."""
    subdomains: bool
    path: str
    secure: bool
    expires: int | None
    """Unix time; ``None``: a cookie of the browser session."""
    name: str
    value: str = field(repr=False)
    http_only: bool = False

    def reaches(self, host: str) -> bool:
        """The cookie goes to ``host``, or to a host that ``*.domain`` names."""
        if host.startswith("*."):
            if f".{self.domain}".endswith(host[1:]) and f"*.{self.domain}" != host:
                return True
            host = host[2:]
            return self.subdomains and f".{host}".endswith(f".{self.domain}")
        return host == self.domain or (self.subdomains and host.endswith(f".{self.domain}"))

    def expired(self, now: float | None = None) -> bool:
        return self.expires is not None and self.expires <= (time.time() if now is None else now)

    def line(self) -> str:
        return "\t".join(
            (
                f"{HTTP_ONLY if self.http_only else ''}{'.' if self.subdomains else ''}"
                f"{self.domain}",
                "TRUE" if self.subdomains else "FALSE",
                self.path,
                "TRUE" if self.secure else "FALSE",
                str(self.expires or 0),
                self.name,
                self.value,
            )
        )

    def cookie(self) -> Cookie:
        # the standard library knows a host without a dot, such as localhost, as NAME.local
        domain = self.domain if "." in self.domain else f"{self.domain}.local"
        return Cookie(
            version=0,
            name=self.name,
            value=self.value,
            port=None,
            port_specified=False,
            domain=f".{domain}" if self.subdomains else domain,
            domain_specified=self.subdomains,
            domain_initial_dot=self.subdomains,
            path=self.path,
            path_specified=True,
            secure=self.secure,
            expires=self.expires,
            discard=self.expires is None,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": ""} if self.http_only else {},
        )


def parse_cookies_txt(text: str, source: str) -> tuple[list[StoredCookie], list[int]]:
    """The cookies of a file and the numbers of the lines that are not cookies.

    Errors and the numbers never repeat a line: it may hold a secret.
    """
    text = text.removeprefix("\ufeff")
    if text.lstrip()[:1] in ("[", "{"):
        raise UsageError(
            f"{source} looks like JSON: export the cookies in the Netscape format (cookies.txt)"
        )
    found: dict[tuple[str, str, str], StoredCookie] = {}
    unreadable: list[int] = []
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip("\r")
        http_only = line.startswith(HTTP_ONLY)
        if http_only:
            line = line.removeprefix(HTTP_ONLY)
        elif not line.strip() or line.lstrip().startswith("#"):
            continue
        cookie = _parse_line(line, http_only)
        if cookie is None:
            unreadable.append(number)
        else:  # the later line of the same cookie wins, as in a browser
            found[cookie.domain, cookie.path, cookie.name] = cookie
    if not found:
        raise UsageError(
            f"{source} has no cookies in the Netscape format (cookies.txt): a line per cookie, "
            "seven fields separated with tabs"
        )
    return list(found.values()), unreadable


def _parse_line(line: str, http_only: bool) -> StoredCookie | None:
    fields = line.split("\t")
    if len(fields) == 6:
        fields.append("")  # some exporters drop the tab before an empty value
    if len(fields) != 7:
        return None
    domain, subdomains, path, secure, expires, name, value = fields
    host = ascii_host(domain.strip().removeprefix("."))
    if not host or not name or _UNSAFE.search(name) or "=" in name or _UNSAFE.search(value):
        return None
    try:
        until = int(float(expires or 0))
    except (ValueError, OverflowError):
        return None
    return StoredCookie(
        domain=host,
        subdomains=subdomains.strip().upper() == "TRUE",
        path=path if path.startswith("/") else "/",
        secure=secure.strip().upper() == "TRUE",
        expires=min(until, MAX_EXPIRES) if until > 0 else None,
        name=name,
        value=value,
        http_only=http_only,
    )


def cookies_txt(cookies: Iterable[StoredCookie]) -> str:
    return "\n".join((HEADER, *(cookie.line() for cookie in cookies), ""))


class LoginCookieJar(CookieJar):
    """The cookie jar of a capture: each login in it has a jar of its own.

    A request to a site of a login takes cookies only from the jar of that login, and what
    the site sets goes there. All other cookies stay in this jar, which is the one that
    iterating and :meth:`HttpSession.save_cookies` see: a login never gets into a capture
    folder. ``https_only`` leaves requests without TLS outside the logins.
    """

    def __init__(
        self,
        logins: Iterable[tuple[Sequence[str], Iterable[StoredCookie]]],
        *,
        https_only: bool = False,
    ) -> None:
        super().__init__()
        self._https_only = https_only
        self._logins = [_login(hosts, cookies) for hosts, cookies in logins]
        self._browser: tuple[tuple[str, ...], CookieJar] | None = None

    def follow_browser(self, hosts: Sequence[str], cookies: Iterable[StoredCookie]) -> None:
        """Take the login that the profile of a browser has now, instead of what it had."""
        self._browser = _login(hosts, cookies)

    def login_for(self, url: str) -> CookieJar | None:
        """The jar of the login that a request for ``url`` belongs to."""
        parts = urlsplit(url)
        if self._https_only and parts.scheme != "https":
            return None
        for hosts, jar in (*self._logins, *([self._browser] if self._browser else [])):
            if host_allowed(parts.hostname or "", hosts):
                return jar
        return None

    def add_cookie_header(self, request: urllib.request.Request) -> None:
        jar = self.login_for(request.get_full_url())
        if jar is None:
            super().add_cookie_header(request)
        else:
            jar.add_cookie_header(request)

    def extract_cookies(self, response: HTTPResponse, request: urllib.request.Request) -> None:
        jar = self.login_for(request.get_full_url())
        if jar is None:
            super().extract_cookies(response, request)
        else:
            jar.extract_cookies(response, request)


def _login(
    hosts: Sequence[str], cookies: Iterable[StoredCookie]
) -> tuple[tuple[str, ...], CookieJar]:
    # by default the library sends a cookie of a host to its subdomains too
    jar = CookieJar(DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
    for cookie in cookies:
        jar.set_cookie(cookie.cookie())
    return tuple(hosts), jar


def ends_session(url: str) -> bool:
    """The address looks like the link that logs out: a crawl with a login must not open it.

    A whole path segment or a name or value of the query must say so: ``/user/logout``,
    ``/wp-login.php?action=logout``, ``/index.php?title=Special:UserLogout``, ``?logout=yes``,
    ``?task=user.logout``, ``/#/logout``. ``/articles/how-to-log-out`` is an article.
    """
    parts = urlsplit(url)
    # some sites built with JavaScript keep the address of a page after the #
    route = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    route = route.lstrip("/!").replace("?", "/")
    words = re.split(r"[/&;=]", unquote(f"{parts.path}/{parts.query}/{route}"))
    return any(_ENDS_SESSION.fullmatch(word.strip()) for word in words)


__all__ = [
    "LoginCookieJar",
    "StoredCookie",
    "cookies_txt",
    "ends_session",
    "parse_cookies_txt",
]
