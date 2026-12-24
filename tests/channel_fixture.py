"""A capture of a channel, written into a storage without a run: messages of every sort, media,
albums, comments and as many plain messages as a test wants."""

from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import struct
import wave
import zlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from maruvan_core.catalog import Catalog
from maruvan_core.catalog.index import rebuild

PROJECT = "prj_01HZZZZZZZZZZZZZZZZZZZZZZZ"
CAPTURE = "cap_01HZZZZZZZZZZZZZZZZZZZZZZZ"
HOME = "https://t.me/lighthouse"
START = dt.datetime(2025, 1, 1, 12, tzinfo=dt.UTC)
STEP = dt.timedelta(hours=7)
LAST = 60
"""The number of the last special message; the plain ones come before and after them."""


def png(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    def chunk(name: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        )

    rows = b"".join(
        b"\x00"
        + bytes(color[n % 3] if (x + y) % 32 else 255 for x in range(width) for n in range(3))
        for y in range(height)
    )
    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    parts = [chunk(b"IHDR", head), chunk(b"IDAT", zlib.compress(rows)), chunk(b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(parts)


def tone(seconds: float = 1.0) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(1)
        sound.setframerate(8000)
        sound.writeframes(bytes(128 + (n % 40) for n in range(int(8000 * seconds))))
    return out.getvalue()


class Channel:
    """The entities and the files of a capture, in the shape of the Telegram strategies."""

    def __init__(self, messages: int = LAST) -> None:
        self.files: dict[str, bytes] = {}
        self.entities: list[dict[str, Any]] = []
        self.count = max(messages, LAST)
        self._fill()

    # --- parts ----------------------------------------------------------------------------

    def file(self, n: int, name: str, data: bytes, mime: str, kind: str, **extra: Any) -> str:
        entity_id = f"ent_media_{n}_{name.partition('.')[0]}"
        path = f"data/media/{n}/{name}"
        self.files[path] = data
        self.entities.append(
            {
                "id": entity_id,
                "kind": "media",
                "native_id": f"lighthouse/{n}/{name}",
                "parent_id": f"ent_{n}",
                "file": {"path": path, "size": len(data), "mime": mime, "sha256": "0" * 64},
                "extra": {"type": kind, "name": extra.pop("title", None), **extra},
            }
        )
        return entity_id

    def message(self, n: int, text: str = "", html: str | None = None, **more: Any) -> None:
        media = more.pop("media", [])
        self.entities.append(
            {
                "id": f"ent_{n}",
                "kind": "message",
                "native_id": f"lighthouse/{n}",
                "url": f"{HOME}/{n}",
                "created_at": (START + STEP * n).isoformat(),
                "text": text,
                "content_html": html if html is not None else text.replace("\n", "<br>"),
                "author": {"name": "Lighthouse"},
                "metrics": {"views": 1000 + n, **more.pop("metrics", {})},
                "attachments": [{"entity_id": one, "role": role} for role, one in media],
                "extra": {},
                **more,
            }
        )

    def comment(self, post: int, n: int, author: str, text: str, **more: Any) -> None:
        self.entities.append(
            {
                "id": f"ent_c{n}",
                "kind": "comment",
                "native_id": f"lighthouse/{post}/{n}",
                "url": f"{HOME}/{post}?comment={n}",
                "created_at": (START + STEP * post + dt.timedelta(minutes=n)).isoformat(),
                "text": text,
                "content_html": text,
                "thread_id": f"ent_{post}",
                "author": {"name": author},
                "attachments": [],
                "extra": {},
                **more,
            }
        )

    # --- the channel ----------------------------------------------------------------------

    def _fill(self) -> None:
        self.files["data/media/avatar.png"] = png(96, 96, (30, 90, 160))
        self.entities += [
            {
                "id": "ent_avatar",
                "kind": "media",
                "native_id": "lighthouse/avatar",
                "file": {
                    "path": "data/media/avatar.png",
                    "size": len(self.files["data/media/avatar.png"]),
                    "mime": "image/png",
                    "sha256": "0" * 64,
                },
                "extra": {"type": "photo", "role": "avatar"},
            },
            {
                "id": "ent_channel",
                "kind": "channel",
                "native_id": "lighthouse",
                "url": HOME,
                "title": "Lighthouse",
                "text": "News of the lighthouse.\nWrite to https://lighthouse.example/mail",
                "attachments": [{"entity_id": "ent_avatar", "role": "photo"}],
                "extra": {"username": "lighthouse", "verified": True, "subscribers": 12345},
            },
        ]
        special = {
            n: getattr(self, f"_m{n}") for n in range(1, LAST + 1) if hasattr(self, f"_m{n}")
        }
        for n in range(1, self.count + 1):
            if n in special:
                special[n](n)
            else:
                lines = "\n".join(f"Line {k} of the log." for k in range(1, n % 5 + 1))
                self.message(n, f"Watch {n}. {lines}")

    def _m1(self, n: int) -> None:
        self.message(n, "", extra={"service": "channel_create"})

    def _m10(self, n: int) -> None:
        self.message(
            n,
            "Bold and code, a quote",
            "<b>Bold</b> and <code>code</code>, <a href='https://lighthouse.example/a'>a link</a>"
            "<blockquote>a quote</blockquote><pre>print(1)</pre>",
        )

    def _m12(self, n: int) -> None:
        photo = self.file(n, "photo.png", png(640, 400, (200, 80, 40)), "image/png", "photo")
        self.message(n, "The lamp room", media=[("photo", photo)], extra={"pinned": True})

    def _m13(self, n: int) -> None:
        photo = self.file(n, "one.png", png(400, 400, (40, 140, 80)), "image/png", "photo")
        extra = {"grouped_id": 77}
        self.message(n, "The stairs", media=[("photo", photo)], extra=extra)

    def _m14(self, n: int) -> None:
        photo = self.file(n, "two.png", png(300, 500, (120, 60, 160)), "image/png", "photo")
        self.message(n, "", media=[("photo", photo)], extra={"grouped_id": 77})

    def _m15(self, n: int) -> None:
        photo = self.file(n, "three.png", png(500, 300, (160, 140, 30)), "image/png", "photo")
        self.message(n, "", media=[("photo", photo)], extra={"grouped_id": 77})

    def _m16(self, n: int) -> None:
        voice = self.file(n, "voice.wav", tone(), "audio/wav", "voice", duration=1)
        self.message(n, "", media=[("voice", voice)])

    def _m17(self, n: int) -> None:
        paper = self.file(
            n, "plan.html", b"<script>alert(1)</script>", "text/html", "document", title="plan.html"
        )
        self.message(n, "The plan", media=[("document", paper)])

    def _m19(self, n: int) -> None:
        app = self.file(n, "app.apk", b"PK", "application/zip", "document", title="Lamp.APK")
        self.message(n, "The app", media=[("document", app)])

    def _m18(self, n: int) -> None:
        info = {"type": "video", "state": "skipped", "reason": "max_media_bytes", "duration": 95}
        self.message(n, "A long film", extra={"media": info})

    def _m20(self, n: int) -> None:
        self.message(
            n,
            "Answer to the stairs: see the lamp room and this",
            f"Answer to the stairs: see <a href='{HOME}/12'>the lamp room</a> and "
            "<a href='javascript:alert(1)'>this</a><script>alert(1)</script>",
            reply_to_id="ent_14",
            extra={"reply_to": {"id": 14}},
        )

    def _m21(self, n: int) -> None:
        source = {"name": "Harbour", "url": "https://t.me/harbour/5"}
        self.message(n, "Ships today", extra={"forwarded_from": source, "edited": True})

    def _m22(self, n: int) -> None:
        options = [{"text": "Red", "voters": 3}, {"text": "White", "voters": 1}]
        poll = {"question": "Which color?", "options": options, "total_voters": 4}
        self.message(n, "", extra={"poll": poll})

    def _m23(self, n: int) -> None:
        self.message(
            n, "Thank you", metrics={"reactions": {"👍": 12, "custom:99": 2}, "forwards": 3}
        )

    def _m24(self, n: int) -> None:
        link = {
            "url": "https://lighthouse.example/a",
            "site_name": "Lighthouse",
            "title": "How a lamp works",
            "description": "In short.",
        }
        self.message(n, "Read https://lighthouse.example/a", extra={"link_preview": link})

    def _m30(self, n: int) -> None:
        self.message(n, "What do you think?")
        self.comment(n, 101, "Anna", "Good")
        self.comment(n, 102, "Boris", "Better", reply_to_id="ent_c101")
        self.comment(n, 103, "Clara", "The best keeper")

    # --- the capture ----------------------------------------------------------------------

    def write(self, storage: Path, *, broken: Iterable[str] = ()) -> Path:
        """Write the capture and put it into the catalog; ``broken`` lines go to the entities."""
        return write_capture(
            storage,
            self.files,
            self.entities,
            url=HOME,
            resource_type="telegram.channel",
            strategy="telegram.channel.mtproto",
            broken=broken,
        )


def write_capture(
    storage: Path,
    files: dict[str, bytes],
    entities: Iterable[dict[str, Any]],
    *,
    url: str,
    resource_type: str,
    strategy: str,
    broken: Iterable[str] = (),
    name: str = "lighthouse",
    collection: str = "default",
    number: int = 0,
) -> Path:
    """A finished capture of the project "Lighthouse" with these entities and files. Another
    ``name`` and ``number`` make another project, for a storage with several."""
    project_id, capture_id = PROJECT, CAPTURE
    if number:
        project_id, capture_id = (f"{one[:-2]}{number:02}" for one in (PROJECT, CAPTURE))
    folder = f"collections/{collection}/projects/{name}/captures/20260301T000000Z-{capture_id}"
    capture = storage / folder
    for path, data in files.items():
        (capture / path).parent.mkdir(parents=True, exist_ok=True)
        (capture / path).write_bytes(data)
    (capture / "data/normalized").mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    stream = capture / "data/normalized/entities.jsonl.gz"
    with gzip.open(stream, "wt", encoding="utf-8", compresslevel=1) as fh:
        for entity in entities:
            counts[entity["kind"]] = counts.get(entity["kind"], 0) + 1
            fh.write(json.dumps(entity, ensure_ascii=False) + "\n")
        for line in broken:
            fh.write(line + "\n")
    manifest = {
        "maruvan": "1.0",
        "capture_id": capture_id,
        "status": "complete",
        "started_at": "2026-03-01T00:00:00Z",
        "finished_at": "2026-03-01T00:05:00Z",
        "project": {
            "id": project_id,
            "name": name,
            "title": name.capitalize(),
            "canonical_url": url,
            "resource_type": resource_type,
        },
        "strategy": {"id": strategy, "version": "1.0"},
        "stats": {"entities": counts},
        "artifacts": [{"path": path, "bytes": len(data)} for path, data in sorted(files.items())],
    }
    (capture / "maruvan.json").write_text(json.dumps(manifest), encoding="utf-8")
    (capture.parents[1] / "project.yaml").write_text(
        f'maruvan: "1.0"\nkind: project\nid: {project_id}\nname: {name}\n'
        f"title: {name.capitalize()}\ndescription: A test.\ntarget:\n  url: {url}\n"
        f"  type: {resource_type}\nstrategy:\n  id: {strategy}\n",
        encoding="utf-8",
    )
    with Catalog.open(storage) as catalog:
        assert rebuild(catalog, storage)["errors"] == []
    return capture
