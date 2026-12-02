"""FTP downloads and directory listings for archiving (FR-NET-15).

``ftplib`` runs in a worker thread. A file becomes a WARC ``resource`` record, and the
control conversation a ``metadata`` record next to it, as wpull does. A password in the
URL is not supported yet: logins with a password will come from credentials. Without a
user name the login is anonymous.
"""

from __future__ import annotations

import asyncio
import contextlib
import ftplib
import hashlib
import mimetypes
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from .errors import UsageError
from .warc import WarcRecorder, mask_url

CHUNK = 64 * 1024
LISTING_MIME = "text/plain"


@dataclass
class FtpResult:
    """A fetched FTP URL: a file, or a directory with its entries."""

    url: str
    is_directory: bool
    body_path: Path
    size: int
    sha256: str
    sha1: str
    mime: str
    reply: int
    ip: str | None = None
    truncated: str | None = None
    control: list[str] = field(default_factory=list)
    entries: list[tuple[str, bool]] = field(default_factory=list)
    """Names in a directory and whether each is a directory itself."""

    def entry_urls(self) -> list[tuple[str, bool]]:
        base = self.url if self.url.endswith("/") else self.url + "/"
        return [
            (base + quote(name) + ("/" if is_dir else ""), is_dir) for name, is_dir in self.entries
        ]


class _Session(ftplib.FTP):
    """ftplib with the control conversation kept for the WARC metadata record."""

    def __init__(self, timeout: float, source_address: tuple[str, int] | None) -> None:
        super().__init__(timeout=timeout, source_address=source_address)
        self.conversation: list[str] = []

    def putcmd(self, line: str) -> None:
        shown = "PASS <masked>" if line.upper().startswith("PASS ") else line
        self.conversation.append(f"> {shown}")
        super().putcmd(line)

    def getresp(self) -> str:
        reply = super().getresp()
        self.conversation.append(f"< {reply}")
        return reply


def _parse_list(lines: list[str]) -> list[tuple[str, bool]]:
    """Names from a Unix-style ``LIST``: the last field, ``d`` in front means a directory."""
    entries = []
    for line in lines:
        parts = line.split(None, 8)
        if len(parts) == 9 and parts[0][:1] in "-dl":
            name = parts[8].split(" -> ", 1)[0]
            if name not in (".", ".."):
                entries.append((name, parts[0].startswith("d")))
    return entries


def _fetch(
    url: str,
    max_bytes: int | None,
    timeout: float,
    temp_dir: Path | None,
    local_address: str | None,
) -> FtpResult:
    parts = urlsplit(url)
    path = unquote(parts.path) or "/"
    source = (local_address, 0) if local_address else None
    ftp = _Session(timeout, source)
    fd, name = tempfile.mkstemp(prefix="maruvan-", suffix=".ftp", dir=temp_dir)
    body = Path(name)
    sha256, sha1 = hashlib.sha256(), hashlib.sha1()
    size, truncated, entries = 0, None, []
    try:
        if parts.password is not None:
            raise UsageError("FTP login with a password is not supported: use anonymous FTP")
        ftp.connect(parts.hostname or "", parts.port or 21)
        ftp.login(unquote(parts.username) if parts.username else "anonymous", "anonymous@")
        ip = str(ftp.sock.getpeername()[0]) if ftp.sock else None
        is_directory = path.endswith("/")
        if not is_directory:
            try:
                ftp.cwd(path)  # a directory named without the final slash
                is_directory = True
            except ftplib.error_perm:
                pass
        with open(fd, "wb") as out:
            if is_directory:
                ftp.cwd(path)
                lines: list[str] = []
                try:
                    facts = list(ftp.mlsd())
                    entries = [
                        (entry, data.get("type") == "dir")
                        for entry, data in facts
                        if data.get("type") in ("file", "dir")
                    ]
                    lines = [f"{data.get('type')} {entry}" for entry, data in facts]
                except ftplib.error_perm:
                    ftp.retrlines("LIST", lines.append)
                    entries = _parse_list(lines)
                data = ("\r\n".join(lines) + "\r\n").encode("utf-8", errors="replace")
                out.write(data)
                size = len(data)
                sha256.update(data)
                sha1.update(data)
                reply = 226
            else:
                ftp.voidcmd("TYPE I")
                with ftp.transfercmd(f"RETR {path}") as conn:
                    while chunk := conn.recv(CHUNK):
                        if max_bytes is not None and size + len(chunk) > max_bytes:
                            chunk = chunk[: max_bytes - size]
                            truncated = "length"
                        size += len(chunk)
                        sha256.update(chunk)
                        sha1.update(chunk)
                        out.write(chunk)
                        if truncated:
                            break
                if truncated:
                    # some servers close the data channel abruptly
                    with contextlib.suppress(Exception):
                        ftp.abort()
                    reply = 226
                else:
                    reply = int(ftp.voidresp()[:3])
        try:
            ftp.quit()
        except Exception:
            ftp.close()
    except BaseException:
        ftp.close()
        body.unlink(missing_ok=True)
        raise
    shown = url if not is_directory or url.endswith("/") else url + "/"
    mime = (
        LISTING_MIME
        if is_directory
        else (mimetypes.guess_type(path)[0] or "application/octet-stream")
    )
    return FtpResult(
        url=shown,
        is_directory=is_directory,
        body_path=body,
        size=size,
        sha256=sha256.hexdigest(),
        sha1=sha1.hexdigest(),
        mime=mime,
        reply=reply,
        ip=ip,
        truncated=truncated,
        control=ftp.conversation,
        entries=entries,
    )


async def ftp_get(
    url: str,
    *,
    max_bytes: int | None = None,
    timeout: float = 60.0,
    temp_dir: Path | None = None,
    local_address: str | None = None,
) -> FtpResult:
    """Download an FTP file or list an FTP directory (a URL ending in ``/``)."""
    return await asyncio.to_thread(_fetch, url, max_bytes, timeout, temp_dir, local_address)


def record(recorder: WarcRecorder, result: FtpResult) -> dict[str, str]:
    """Write the ``resource`` and its ``metadata`` record (control conversation)."""
    with result.body_path.open("rb") as payload:
        ids = recorder.write_resource_stream(
            url=result.url,
            payload=payload,
            payload_length=result.size,
            mime=result.mime,
            truncated=result.truncated,
            ip_address=result.ip,
        )
    fields: dict[str, Any] = {
        "ftp-reply": result.reply,
        "ftp-control": " | ".join(result.control),
        "payload-length": result.size,
    }
    recorder.write_metadata(result.url, fields, concurrent_to=ids["resource"])
    return ids


def public_url(url: str) -> str:
    """The URL without a password, as records and logs show it."""
    return mask_url(urlunsplit(urlsplit(url)))
