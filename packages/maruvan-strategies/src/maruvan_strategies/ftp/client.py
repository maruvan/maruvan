"""FTP client of ``storage.ftp``: ``ftplib`` that records its control conversation.

The conversation (commands and replies) goes to WARC metadata records next to each listing
and file, as Heritrix does; the password is never recorded. File names are decoded with the
encoding the project sets (``utf-8``, ``cp1251``, ``koi8-r``…): bytes that do not fit are kept
as surrogate escapes, so every name can be sent back to the server exactly as it came.
"""

from __future__ import annotations

import contextlib
import ftplib
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote, unquote_to_bytes, urlsplit

from maruvan_core import bandwidth

ANONYMOUS_USER = "anonymous"
ANONYMOUS_PASSWORD = "anonymous@"
"""RFC 1635 asks for an e-mail address; Maruvan sends no personal data instead."""
BLOCK_SIZE = 65536


@dataclass(frozen=True)
class FtpTarget:
    """Host, port and path of an ``ftp://`` link; the path is decoded with ``encoding``."""

    host: str
    port: int
    path: str
    encoding: str

    @classmethod
    def from_url(cls, url: str, encoding: str) -> FtpTarget:
        parts = urlsplit(url)
        if parts.scheme.lower() != "ftp" or not parts.hostname:
            raise ValueError(f"not an ftp:// link: {url}")
        raw = unquote_to_bytes(parts.path or "/")
        path = raw.decode(encoding, "surrogateescape") or "/"
        return cls(parts.hostname, parts.port or 21, path, encoding)

    def url(self, path: str) -> str:
        """``ftp://`` link of a server path, percent-encoding the bytes the server uses."""
        netloc = self.host if self.port == 21 else f"{self.host}:{self.port}"
        raw = path.encode(self.encoding, "surrogateescape")
        return f"ftp://{netloc}{quote(raw, safe='/')}"


class RecordingFtp(ftplib.FTP):
    """``ftplib.FTP`` that keeps the conversation and tolerates undecodable names."""

    def __init__(self, *, encoding: str, timeout: float, address: str | None = None) -> None:
        super().__init__(encoding=encoding, timeout=timeout)
        self.address = address
        """IP address to connect to instead of resolving the host (FR-NET-12)."""
        self.conversation: list[str] = []
        self.features: set[str] = set()
        self.commands = 0

    def connect(
        self,
        host: str = "",
        port: int = 0,
        timeout: float = -999,
        source_address: tuple[str, int] | None = None,
    ) -> str:
        if host:
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address
        self.sock = socket.create_connection(
            (self.address or self.host, self.port), self.timeout, source_address=self.source_address
        )
        self.af = self.sock.family
        self.file = self.sock.makefile("r", encoding=self.encoding, errors="surrogateescape")
        self.welcome = self.getresp()
        return self.welcome

    def putline(self, line: str) -> None:
        if "\r" in line or "\n" in line:
            raise ValueError("an illegal newline character should not be contained")
        shown = "PASS <masked>" if line[:5].upper() == "PASS " else line
        self.conversation.append(f"> {shown}")
        self.commands += 1
        assert self.sock is not None
        self.sock.sendall((line + ftplib.CRLF).encode(self.encoding, "surrogateescape"))

    def getmultiline(self) -> str:
        reply: str = super().getmultiline()
        self.conversation.extend(f"< {line}" for line in reply.split("\n"))
        return reply

    @property
    def peer_ip(self) -> str | None:
        if self.sock is None:
            return None
        try:
            return str(self.sock.getpeername()[0])
        except OSError:
            return None

    def login_anonymous(self) -> None:
        self.login(ANONYMOUS_USER, ANONYMOUS_PASSWORD)
        try:
            reply = self.sendcmd("FEAT")
        except ftplib.Error:
            reply = ""
        self.features = {
            line.strip().split(" ", 1)[0].upper()
            for line in reply.split("\n")[1:-1]
            if line.strip()
        }
        if "UTF8" in self.features and self.encoding.lower().replace("-", "") == "utf8":
            with contextlib.suppress(ftplib.Error):
                self.sendcmd("OPTS UTF8 ON")

    def retrieve(
        self,
        command: str,
        sink: Callable[[bytes], object],
        *,
        binary: bool,
        rest: int | None = None,
    ) -> str:
        """Run a transfer command and pass the data to ``sink``; returns the final reply."""
        self.voidcmd("TYPE I" if binary else "TYPE A")
        with self.transfercmd(command, rest) as conn:
            limit = bandwidth.shared()  # FR-NET-07
            while data := conn.recv(limit.read_size(BLOCK_SIZE)):
                sink(data)
                limit.take_blocking(len(data))
        return self.voidresp()

    def shutdown(self) -> None:
        try:
            self.quit()
        except (OSError, EOFError, ftplib.Error):
            pass
        finally:
            self.close()


def reply_code(exc: BaseException) -> str:
    """The three-digit code of an ``ftplib`` error, or an empty string."""
    text = str(exc)
    return text[:3] if text[:3].isdigit() else ""


__all__ = [
    "ANONYMOUS_PASSWORD",
    "ANONYMOUS_USER",
    "FtpTarget",
    "RecordingFtp",
    "reply_code",
]
