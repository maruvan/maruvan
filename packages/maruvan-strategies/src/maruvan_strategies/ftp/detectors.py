"""Detector of ``ftp://`` links: folder or file, anonymous login allowed or not."""

from __future__ import annotations

import asyncio
import ftplib
import posixpath
import time
from typing import ClassVar
from urllib.parse import urlsplit

from maruvan_core.detect import ProbeContext, make_candidate
from maruvan_core.plugin_api import ResourceCandidate

from .client import FtpTarget, RecordingFtp, reply_code
from .storage import first_line

PROBE_TIMEOUT = 10.0


class FtpDetector:
    id: ClassVar[str] = "ftp"
    priority: ClassVar[int] = 90
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        return 1.0 if urlsplit(url).scheme.lower() == "ftp" else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        remaining = ctx.deadline - time.monotonic()
        if ctx.requests >= ctx.max_requests or remaining <= 0:
            return []
        ctx.requests += 1
        target = FtpTarget.from_url(url, "utf-8")
        timeout = min(PROBE_TIMEOUT, remaining)
        try:
            kind, size, evidence = await asyncio.wait_for(
                asyncio.to_thread(_probe, target, timeout), timeout + 1
            )
        except (OSError, EOFError, TimeoutError, ftplib.Error):
            return []
        name = posixpath.basename(target.path.rstrip("/")) or target.host
        if kind == "needs_auth":
            return [
                make_candidate(
                    "ftp.folder",
                    "folder",
                    url,
                    confidence=0.6,
                    title=name,
                    platform="ftp",
                    evidence=evidence,
                    access={"level": "needs_auth"},
                )
            ]
        return [
            make_candidate(
                f"ftp.{kind}",
                kind,
                url,
                confidence=0.95,
                title=name,
                platform="ftp",
                evidence=evidence,
                access={"level": "public"},
                estimate={"bytes": size} if size is not None else {},
            )
        ]


def _probe(target: FtpTarget, timeout: float) -> tuple[str, int | None, list[str]]:
    """``(folder | file | needs_auth, size, evidence)`` after an anonymous login."""
    client = RecordingFtp(encoding=target.encoding, timeout=timeout)
    try:
        client.connect(target.host, target.port)
        evidence = [f"FTP greeting: {first_line(client.welcome)[:120]}"]
        try:
            client.login_anonymous()
        except ftplib.error_perm as exc:
            if reply_code(exc) in ("530", "331", "332"):
                return "needs_auth", None, [*evidence, f"anonymous login refused: {exc}"]
            raise
        try:
            client.cwd(target.path)
            return "folder", None, [*evidence, "anonymous login, folder"]
        except ftplib.error_perm:
            client.voidcmd("TYPE I")
            size = client.size(target.path)
            return "file", size, [*evidence, "anonymous login, file"]
    finally:
        client.shutdown()


__all__ = ["FtpDetector"]
