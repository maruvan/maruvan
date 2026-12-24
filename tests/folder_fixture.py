"""A capture of a shared folder, written into a storage without a run: files of every sort,
folders in folders, files that were not saved and as many plain files as a test wants."""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from channel_fixture import png, tone, write_capture
from maruvan_core.warc import WarcRecorder

HOME = "https://cloud.example.org/s/lighthouse"
START = dt.datetime(2024, 5, 1, 9, tzinfo=dt.UTC)
README = """# Lighthouse archive

Plans, *photos* and [the log](docs/log.txt). See <https://example.org/tower>.

![The tower](photos/photo%202.png)

| Part | Year |
|------|-----:|
| Lamp | 1901 |

- lamp
- stairs
  1. first

```sh
echo "light"
```

<script>alert(1)</script><img src="https://evil.example/track.png" alt="tracker">
"""
RECORDS = "data/api/listed-00000.warc.gz"
LISTED = b"PK\x05\x06" + b"\0" * 18
"""A file that only a WARC record has."""
LOG = "Журнал смотрителя маяка\nНочь прошла спокойно, огонь горел до утра.\n" * 4


def pdf(text: str, target: str = "https://example.org/") -> bytes:
    """A page with a text and a link."""
    body = f"BT /F1 36 Tf 40 200 Td ({text}) Tj ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 300] /Contents 4 0 R "
        "/Annots [6 0 R] /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(body)} >>\nstream\n{body}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Type /Annot /Subtype /Link /Rect [30 180 350 240] "
        f"/A << /S /URI /URI ({target}) >> >>",
    ]
    out, places = b"%PDF-1.7\n", []
    for number, one in enumerate(objects, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{one}\nendobj\n".encode()
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    end = f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF"
    return out + f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}{end}".encode()


def warc(url: str, body: bytes) -> tuple[bytes, str]:
    """A WARC file with one answer, and the id of its record."""
    with tempfile.TemporaryDirectory() as folder:
        recorder = WarcRecorder(Path(folder), "t", {})
        ids = recorder.write_exchange(
            method="GET",
            url=url,
            request_headers=[],
            status=200,
            reason="OK",
            http_version="HTTP/1.1",
            response_headers=[("Content-Type", "application/zip")],
            payload=io.BytesIO(body),
            payload_length=len(body),
        )
        recorder.close()
        return recorder.files[0].read_bytes(), ids["response"]


class Folder:
    """The entities and the files of a capture, in the shape of the cloud strategies."""

    def __init__(self, plain: int = 0) -> None:
        self.files: dict[str, bytes] = {}
        self.entities: list[dict[str, Any]] = []
        self._fill()
        self.folder("many", "root", title="Many")
        for n in range(plain):
            self.file("many", f"record {n}.txt", f"record {n}\n".encode() * (n % 7 + 1), day=n)

    def folder(self, name: str, parent: str | None, *, title: str | None = None) -> None:
        self.entities.append(
            {
                "id": f"ent_{name}",
                "kind": "folder",
                "native_id": name,
                "parent_id": f"ent_{parent}" if parent else None,
                "title": title or name,
                "extra": {"path": f"/{name}"},
            }
        )

    def file(
        self,
        parent: str | None,
        name: str,
        data: bytes | None,
        mime: str = "application/octet-stream",
        *,
        day: int = 0,
        file: dict[str, Any] | None = None,
        **more: Any,
    ) -> dict[str, Any]:
        path = f"data/files/{parent or 'top'}/{name}"
        moment = (START + dt.timedelta(days=day)).isoformat()
        entity: dict[str, Any] = {
            "id": f"ent_{parent or 'top'}_{name.replace(' ', '_')}",
            "kind": "file",
            "native_id": f"{parent}/{name}",
            "parent_id": f"ent_{parent}" if parent else None,
            "title": name,
            "url": f"{HOME}/{parent}/{name}",
            "created_at": moment,
            "file": None,
            "extra": {"path": f"/{parent}/{name}", **more.pop("extra", {})},
            **more,
        }
        if data is not None:
            self.files[path] = data
            entity["file"] = {
                "path": path,
                "size": len(data),
                "mime": mime,
                "sha256": "a" * 64,
                **(file or {}),
            }
        self.entities.append(entity)
        return entity

    def _fill(self) -> None:
        self.folder("root", None, title="Archive")
        self.folder("docs", "root")
        self.folder("photos", "root")
        self.folder("deep", "root")
        self.folder("deeper", "deep")
        self.folder("deepest", "deeper")
        self.file("deepest", "treasure.txt", b"gold\n", "text/plain", day=3)
        self.file("root", "README.md", README.encode(), "text/markdown", day=9)
        self.file("docs", "log.txt", LOG.encode("cp1251"), "text/plain", day=1)
        self.file(
            "docs",
            "parts.csv",
            b'part;year;"about; more"\nlamp;1901;"brass, ""heavy"""\nstairs;1899;\n',
            "text/csv",
            day=2,
        )
        self.file("docs", "report.pdf", pdf("Lighthouse"), "application/pdf", day=4)
        self.file("docs", "page.html", b"<script>alert(1)</script>\n<p>x</p>\n", "text/html")
        self.file("docs", "setup.exe", b"MZ\x00\x00 not a program", "application/x-msdownload")
        self.file("docs", "long.log", b"a line of the log\n" * 60_000, "text/plain", day=5)
        self.file("docs", "blob.xyz", bytes(range(256)) * 4)
        self.file("docs", "notes", "Заметка без расширения\n".encode())
        self.file(
            "docs",
            "changed.txt",
            b"new words\n",
            "text/plain",
            day=6,
            file={"checksum_match": False, "source_checksums": {"md5": "b" * 32}},
            extra={"listed_size": 12},
            author={"name": "Keeper"},
            text="The version of May.",
        )
        self.file(
            "docs",
            "same.txt",
            b"the same words\n",
            "text/plain",
            file={"checksum_match": True, "source_checksums": {"sha256": "a" * 64}},
        )
        self.file(
            "docs",
            "huge.zip",
            None,
            extra={"listed_size": 5_000_000_000, "not_saved": "skipped:max_file_size"},
        )
        self.files[RECORDS], record = warc(f"{HOME}/docs/listed.zip", LISTED)
        self.file(
            "docs",
            "listed.zip",
            None,
            raw_ref={"artifact": RECORDS, "locator": record},
            content_hash=f"sha256:{hashlib.sha256(LISTED).hexdigest()}",
            extra={"payload_policy": "warc-only", "size": len(LISTED)},
        )
        plan = self.file("docs", "Plan", b"PK\x03\x04", "application/msword", day=7)
        for name, data in (("Plan.pdf", pdf("Plan")), ("Plan.txt", b"The plan\n")):
            one = self.file("docs", name, data)
            one["parent_id"] = plan["id"]
        for n, color in ((1, (200, 40, 40)), (2, (40, 160, 60)), (10, (40, 60, 200))):
            self.file("photos", f"photo {n}.png", png(64, 48, color), "image/png", day=n)
        self.file(
            "photos",
            "drawing.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">'
            b'<script>alert(1)</script><rect width="40" height="40" fill="teal"/></svg>',
            "image/svg+xml",
            day=20,
        )
        self.file("photos", "scan.tiff", b"II*\x00", "image/tiff", day=21)
        self.file("photos", "horn.wav", tone(), "audio/wav", day=22)

    def write(self, storage: Path, *, broken: Iterable[str] = ()) -> Path:
        """Write the capture and put it into the catalog; ``broken`` lines go to the entities."""
        return write_capture(
            storage,
            self.files,
            self.entities,
            url=HOME,
            resource_type="cloud.nextcloud",
            strategy="cloud.nextcloud.public",
            broken=broken,
        )
