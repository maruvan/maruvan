"""A whole package, written into a storage without a run: a WARC file with records of every
sort, a job log, raw files and the files of BagIt with their checksums."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from channel_fixture import png, write_capture
from folder_fixture import pdf

SITE = "https://lighthouse.example.org"
WARC = "data/web/archive/lighthouse.warc.gz"
LOG = "data/logs/maruvan.jsonl"
NOTES = "data/raw/notes.md"
FILM = "data/files/film.bin"
ENTITIES = "data/normalized/entities.jsonl.gz"
PAGE = "<title>Маяк</title><script>alert(1)</script><p>Огонь горит</p>\n"
DATE = "2026-03-01T00:00:{:02}Z"


def number(n: int) -> str:
    """The id of the record ``n``."""
    return f"urn:uuid:00000000-0000-4000-8000-{n:012}"


class Package:
    """What the package of a site has. ``plain`` pages come after the records with a name."""

    def __init__(self, plain: int = 0) -> None:
        self.stream = io.BytesIO()
        self.writer = WARCWriter(self.stream, gzip=True)
        self.count = 0
        self.ids: dict[str, str] = {}
        """The id of a record by its name."""
        self._fill()
        for n in range(plain):
            self.record("response", f"{SITE}/plain/{n}", b"plain", "text/plain")
        self.files: dict[str, bytes] = {
            NOTES: b"# Notes\n\nThe *keeper* wrote this.\n",
            FILM: b"\x00\x01film" * 10,
            LOG: self.log(),
        }
        self.roles = {WARC: "warc", LOG: "log", NOTES: "raw", FILM: "file"}

    def record(
        self,
        kind: str,
        url: str | None,
        body: bytes,
        mime: str = "text/html",
        *,
        name: str | None = None,
        line: str = "200 OK",
        http: list[tuple[str, str]] | None = None,
        **warc: str,
    ) -> None:
        self.count += 1
        self.ids[name or f"{self.count}"] = number(self.count)
        headers = {
            "WARC-Record-ID": f"<{number(self.count)}>",
            "WARC-Date": DATE.format(self.count % 60),
            **{f"WARC-{key.replace('_', '-')}": value for key, value in warc.items()},
        }
        message = None
        if kind in ("response", "revisit"):
            message = StatusAndHeaders(
                line, [("Content-Type", mime), *(http or [])], protocol="HTTP/1.1"
            )
        elif kind == "request":
            message = StatusAndHeaders(line, http or [], is_http_request=True)
        self.writer.write_record(
            self.writer.create_warc_record(
                url,
                kind,
                payload=io.BytesIO(body),
                length=len(body),
                http_headers=message,
                warc_content_type="" if message else mime,
                warc_headers_dict=headers,
            )
        )

    def _fill(self) -> None:
        self.record(
            "warcinfo", None, b"software: Maruvan\r\n", "application/warc-fields", name="info"
        )
        self.record(
            "response",
            f"{SITE}/",
            PAGE.encode("cp1251"),
            "text/html; charset=windows-1251",
            name="page",
            http=[("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")],
        )
        page = f"<{self.ids['page']}>"
        self.record(
            "request",
            f"{SITE}/",
            b"",
            name="request",
            line="GET / HTTP/1.1",
            http=[("Host", "lighthouse.example.org")],
            Concurrent_To=page,
        )
        self.record(
            "response", f"{SITE}/api?q=%D0%BC%D0%B0%D1%8F%D0%BA", b'{"b":["\xd0\xbe"]}',
            "application/json", name="json",
        )  # fmt: skip
        self.record(
            "response",
            f"{SITE}/words",
            gzip.compress("Сжатый текст\n".encode()),
            "text/plain; charset=utf-8",
            name="packed",
            http=[("Content-Encoding", "gzip")],
        )
        self.record(
            "response",
            f"{SITE}/swells",
            gzip.compress(b"a" * 10_000),
            "text/plain",
            name="swells",
            http=[("Content-Encoding", "gzip")],
        )
        self.record(
            "response",
            f"{SITE}/download?id=7",
            png(32, 24, (20, 120, 200)),
            "image/png",
            name="picture",
            http=[("Content-Disposition", 'attachment; filename="../lamp.png"')],
        )
        self.record("response", f"{SITE}/plan.pdf", pdf("Plan"), "application/pdf", name="pdf")
        self.record("response", f"{SITE}/gone", b"no\n", "text/plain", name="gone", line="404 No")
        self.record(
            "revisit",
            f"{SITE}/index.html",
            b"",
            name="revisit",
            Refers_To_Target_URI=f"{SITE}/",
            Refers_To_Date=DATE.format(2),
        )
        self.record(
            "metadata",
            f"{SITE}/film",
            f"response-status: 200 OK\r\npayload-stored-at: {FILM}\r\n".encode(),
            "application/warc-fields",
            name="film",
        )
        self.record(
            "response", f"{SITE}/get", b"MZ\x00\x00", "application/octet-stream",
            name="program", http=[("Content-Disposition", "attachment; filename=setup.exe")],
        )  # fmt: skip
        self.record("resource", "javascript:alert(1)", b"words", "text/plain", name="hostile")

    @staticmethod
    def log() -> bytes:
        event: dict[str, Any] = {
            "ts": "2026-03-01T00:00:00Z",
            "job_id": "job_1",
            "project": "lighthouse",
        }
        events = [
            {**event, "event": "log", "level": "info", "message": "crawling the lighthouse"},
            {**event, "event": "state", "state": "running"},
            *(
                {**event, "event": "progress", "phase": "crawl", "done": n, "total": 300}
                for n in range(300)
            ),
            {**event, "event": "warning", "level": "warning", "message": "the lamp is out"},
            {**event, "event": "blocked", "message": "the door is closed", "data": {"status": 403}},
        ]
        return "\n".join([*map(json.dumps, events), "{cut", ""]).encode()

    def write(self, storage: Path) -> Path:
        self.files[WARC] = self.stream.getvalue()
        capture = write_capture(
            storage,
            self.files,
            [{"id": "ent_1", "kind": "page", "title": "Маяк", "url": f"{SITE}/"}],
            url=f"{SITE}/",
            resource_type="website",
            strategy="web.site.http",
        )
        self.seal(capture)
        return capture

    def seal(self, capture: Path) -> None:
        """Write what BagIt and the manifest say of the files."""
        payload = {
            path.relative_to(capture).as_posix(): path.read_bytes()
            for path in sorted((capture / "data").rglob("*"))
            if path.is_file()
        }
        manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
        manifest["artifacts"] = [
            {
                "path": path,
                "role": self.roles.get(path, "normalized"),
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                **({"schema": "urn:maruvan:schema:entity:1.0"} if path == ENTITIES else {}),
            }
            for path, data in payload.items()
        ]
        tags = {
            "maruvan.json": json.dumps(manifest, indent=2).encode(),
            "project.yaml": b"name: lighthouse\n",
            "bagit.txt": b"BagIt-Version: 1.0\nTag-File-Character-Encoding: UTF-8\n",
            "manifest-sha256.txt": sums(payload),
        }
        tags["tagmanifest-sha256.txt"] = sums(tags)
        for name, data in tags.items():
            (capture / name).write_bytes(data)


def sums(files: dict[str, bytes]) -> bytes:
    lines = (f"{hashlib.sha256(data).hexdigest()}  {path}\n" for path, data in files.items())
    return "".join(lines).encode()
