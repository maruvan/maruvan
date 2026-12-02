"""Web capture layout in WACZ 1.1.1 form inside ``data/web/`` (spec section 9.2, FR-VIEW-11).

``archive/*.warc.gz``, ``indexes/index.cdxj``, ``pages/pages.jsonl`` and ``datapackage.json``
are laid out so that ``data/web`` can be served or zipped as WACZ without repacking.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .events import utc_now
from .package import sha256_file

WACZ_VERSION = "1.1.1"


def surt(url: str) -> str:
    """SURT key as used in CDXJ: ``org,example)/path?query``, lowercased, without ``www.``."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    reversed_host = ",".join(reversed(host.split("."))) if host else ""
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{reversed_host}{port})" + (path + query).lower()


def warc_date_to_timestamp(warc_date: str) -> str:
    """``2026-11-28T17:27:47.780473Z`` → ``20261128172747``."""
    digits = "".join(ch for ch in warc_date[:19] if ch.isdigit())
    return digits.ljust(14, "0")


def index_entry(
    *,
    url: str,
    warc_date: str,
    mime: str,
    status: int,
    digest: str,
    length: str,
    offset: str,
    filename: str,
    record_type: str = "response",
) -> tuple[str, str, dict[str, str]]:
    """One CDXJ entry: ``(surt, timestamp, data)``."""
    data = {
        "url": url,
        "mime": "warc/revisit" if record_type == "revisit" else (mime or "unk"),
        "status": str(status),
        "digest": digest,
        "length": length,
        "offset": offset,
        "filename": filename,
    }
    return surt(url), warc_date_to_timestamp(warc_date), data


def page_entry(*, url: str, warc_date: str, title: str | None, status: int) -> dict[str, Any]:
    """One line of ``pages.jsonl``.

    ``id`` is always present: validators read pages.jsonl as a table with the columns of the
    header line (format, id, title), and a page without them would look like a blank row.
    """
    page: dict[str, Any] = {"id": uuid.uuid4().hex, "url": url, "ts": warc_date[:19] + "Z"}
    if title:
        page["title"] = title
    if status != 200:
        page["status"] = status
    return page


@dataclass
class WebIndex:
    """Collects index entries and pages during a crawl and writes the WACZ layout."""

    web_dir: Path
    entries: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    pages: list[dict[str, Any]] = field(default_factory=list)

    def add_record(
        self,
        *,
        url: str,
        warc_date: str,
        mime: str,
        status: int,
        digest: str,
        length: str,
        offset: str,
        filename: str,
        record_type: str = "response",
    ) -> None:
        self.entries.append(
            index_entry(
                url=url,
                warc_date=warc_date,
                mime=mime,
                status=status,
                digest=digest,
                length=length,
                offset=offset,
                filename=filename,
                record_type=record_type,
            )
        )

    def add_page(self, *, url: str, warc_date: str, title: str | None, status: int) -> None:
        self.pages.append(page_entry(url=url, warc_date=warc_date, title=title, status=status))

    def write(self, *, title: str, main_page: str | None) -> list[Path]:
        """Write index, pages and datapackage. Returns the written files."""
        indexes = self.web_dir / "indexes"
        pages_dir = self.web_dir / "pages"
        indexes.mkdir(parents=True, exist_ok=True)
        pages_dir.mkdir(parents=True, exist_ok=True)
        index_path = indexes / "index.cdxj"
        with index_path.open("w", encoding="utf-8") as fh:
            for key, ts, data in sorted(self.entries, key=lambda e: (e[0], e[1])):
                fh.write(
                    f"{key} {ts} {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n"
                )
        pages_path = pages_dir / "pages.jsonl"
        with pages_path.open("w", encoding="utf-8") as fh:
            header = {"format": "json-pages-1.0", "id": "pages", "title": "All Pages"}
            fh.write(json.dumps(header) + "\n")
            for page in self.pages:
                fh.write(json.dumps(page, ensure_ascii=False) + "\n")

        resources = []
        for path in sorted(p for p in self.web_dir.rglob("*") if p.is_file()):
            rel = path.relative_to(self.web_dir).as_posix()
            if rel in ("datapackage.json", "datapackage-digest.json"):
                continue
            resources.append(
                {
                    "name": path.name.lower(),  # data package names are lowercase
                    "path": rel,
                    "hash": f"sha256:{sha256_file(path)}",
                    "bytes": path.stat().st_size,
                }
            )
        package: dict[str, Any] = {
            "profile": "data-package",
            "wacz_version": WACZ_VERSION,
            "title": title,
            "created": utc_now(),
            "modified": utc_now(),
            "software": f"Maruvan/{__version__}",
            "resources": resources,
        }
        if main_page:
            package["mainPageUrl"] = main_page
            first = next((p for p in self.pages if p["url"] == main_page), None)
            if first:
                package["mainPageDate"] = first["ts"]
        datapackage = self.web_dir / "datapackage.json"
        datapackage.write_text(
            json.dumps(package, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        digest = self.web_dir / "datapackage-digest.json"
        digest.write_text(
            json.dumps(
                {"path": "datapackage.json", "hash": f"sha256:{sha256_file(datapackage)}"}, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
        return [index_path, pages_path, datapackage, digest]
