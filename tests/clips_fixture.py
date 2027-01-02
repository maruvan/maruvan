"""A capture of a channel of videos, written into a storage without a run: videos with their
files, subtitles, chapters and comments, two playlists in the channel, and as many plain videos as
a test wants. The entities are made as in a real capture of ``video.ytdlp``."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from channel_fixture import CAPTURE, PROJECT, png, write_capture
from maruvan_core.normalize import CaptureReader, EntityIds
from maruvan_strategies.video.entities import VideoEntities
from maruvan_strategies.video.state import File, Video

HOST = "https://www.youtube.com"
HOME = f"{HOST}/@night"
START = dt.datetime(2026, 1, 1, 12, tzinfo=dt.UTC)
CLIP = (Path(__file__).parent / "fixtures/clip.webm").read_bytes()
"""Twelve seconds of one color, made for these tests."""
TALK = 60
"""Comments of the video that has many."""
WORDS = b"""WEBVTT

STYLE
::cue { color: red }

NOTE made by hand

1
00:00:01.000 --> 00:00:03.500 align:start
<v Anna>The <i>lamp</i> &amp; the sea</v>

00:00:04.000 --> 00:00:06.000
Two lines
of the keeper

00:08.000 --> 00:11.000
Good night
"""
ROLLING = """WEBVTT
Kind: captions
Language: ru

00:00:00.160 --> 00:00:02.389 align:start position:0%
\x20
лампа<00:00:00.400><c> горит</c>

00:00:02.389 --> 00:00:02.399 align:start position:0%
лампа горит
\x20

00:00:02.399 --> 00:00:04.000 align:start position:0%
лампа горит
всю<00:00:03.000><c> ночь</c>

00:00:04.000 --> 00:00:04.010 align:start position:0%
всю ночь
\x20
""".encode()
SUBRIP = b"1\r\n00:00:02,500 --> 00:00:04,000\r\n{\\an8}<b>La lampe</b>\r\n\r\n"


class Clips:
    """What the site gives of the channel, and the files of its videos."""

    def __init__(self, plain: int = 0, *, channel: bool = True) -> None:
        self.files: dict[str, bytes] = {}
        self.infos: dict[str, dict[str, Any]] = {}
        self.lists: list[dict[str, Any]] = []
        self.videos: list[Video] = []
        self.ids = EntityIds(CAPTURE)
        if channel:
            self._fill()
        for n in range(plain):
            self.video(f"plain{n}", f"Record {n}", day=40 + n, listed_in="UC1", view_count=n)

    def id(self, kind: str, native_id: str) -> str:
        return self.ids.of(kind, native_id)

    # --- records --------------------------------------------------------------------------

    def listing(
        self, kind: str, key: str, title: str, *, inside: str | None = None, **info: Any
    ) -> None:
        path = f"raw/yt-dlp/lists/{key}.info.json"
        self.infos[path] = {"_type": "playlist", "title": title, "extractor_key": "Youtube", **info}
        url = HOME if kind == "channel" else f"{HOST}/playlist?list={key}"
        line = {"kind": kind, "key": key, "url": url, "info": path, "items": info.pop("items", 0)}
        self.lists.append(line | ({"listed_in": inside} if inside else {}))

    def video(
        self,
        key: str,
        title: str,
        *,
        day: int | None = 0,
        listed_in: str | None = None,
        files: Iterable[tuple[str, str, str, bytes | None, str | None]] = (),
        **info: Any,
    ) -> None:
        """``files``: the role, the end of the name, the type, the content and the language. One
        without a content is lost."""
        path = f"raw/yt-dlp/videos/{key}.info.json"
        when = None if day is None else int((START + dt.timedelta(days=day)).timestamp())
        self.infos[path] = {
            "id": key,
            "title": title,
            "extractor_key": "Youtube",
            "channel": "Night talks",
            "channel_id": "UC1",
            "timestamp": when,
            "duration": 12,
            **info,
        }
        saved = []
        for role, end, mime, data, lang in files:
            name = f"files/{key}.{end}"
            if data is not None:
                self.files[f"data/{name}"] = data
            size = len(data or b"")
            saved.append(File(role, name, f"{title}.{end}", size, mime, "0" * 64, lang))  # type: ignore[arg-type]
        url = f"{HOST}/watch?v={key}"
        self.videos.append(
            Video(key, url, "saved", title, listed_in=listed_in, info=path, files=tuple(saved))
        )

    # --- the channel ----------------------------------------------------------------------

    def _fill(self) -> None:
        self.listing(
            *("channel", "UC1", "Night talks"),
            description=f"Talks at <night>.\n\nMore: https://example.org/night {HOME}",
            channel="Night talks",
            channel_id="UC1",
            channel_follower_count=1200,
            items=9,
        )
        self.listing("playlist", "PL2", "Storms", inside="UC1", items=2)
        self.listing("playlist", "PL1", "Lamps", inside="UC1", items=1)
        self.listing("playlist", "PL3", "Nothing here", inside="UC1", items=4)
        self.video(
            *("lamp", "The lamp — first night"),
            listed_in="PL1",
            view_count=1500,
            like_count=30,
            comment_count=400,
            description="How the lamp was lit.\nSee https://youtube.com/watch?v=storm and "
            "https://example.com/tower\n\n<script>alert(1)</script>",
            chapters=[
                {"start_time": 0, "end_time": 5, "title": "Dusk"},
                {"start_time": 5, "end_time": 12, "title": "Night"},
            ],
            tags=["lamp", "sea"],
            categories=["Education"],
            series="Lighthouse",
            artists=["Anna", "Boris"],
            width=160,
            height=90,
            files=[
                ("video", "webm", "video/webm", CLIP, None),
                ("thumbnail", "png", "image/png", png(96, 54, (200, 120, 40)), None),
                ("subtitles", "en.vtt", "text/vtt", WORDS, "en"),
                ("captions", "ru-orig.vtt", "text/vtt", ROLLING, "ru-orig"),
                ("subtitles", "fr.srt", "application/x-subrip", SUBRIP, "fr"),
                ("subtitles", "de.ass", "text/x-ssa", b"[Script Info]", "de"),
            ],
            comments=[
                {"id": "c1", "text": "Nice", "author": "@bo", "parent": "root", "timestamp": 200},
                {
                    "id": "c1.r",
                    "text": "Thank you https://example.org/",
                    "author": "@night",
                    "parent": "c1",
                    "author_is_uploader": True,
                    "timestamp": 300,
                    "like_count": 4,
                },
                {
                    "id": "c0",
                    "text": "Read me first",
                    "author": "@night",
                    "parent": "root",
                    "is_pinned": True,
                    "timestamp": 900,
                },
                {"id": "c2", "text": "Early", "author": "@al", "parent": "root", "timestamp": 100},
            ],
        )
        self.video(
            *("storm", "The storm"),
            day=2,
            listed_in="PL2",
            view_count=90,
            description="Rain and wind all night. " * 20 + "At four a schooner passed.",
            files=[("video", "mkv", "video/x-matroska", b"not a film", None)],
        )
        self.video(
            *("lost", "The lost reel"),
            day=3,
            listed_in="PL2",
            files=[("video", "mp4", "video/mp4", None, None)],
        )
        self.video("drawer", "From a drawer", day=None, listed_in="UC1")
        self.video(
            *("talk", "A long talk"),
            day=4,
            listed_in="UC1",
            files=[("video", "m4a", "audio/mp4", b"sound", None)],
            comments=[
                {"id": f"t{n}", "text": f"Opinion {n}", "author": f"@g{n}", "timestamp": 1000 + n}
                for n in range(TALK)
            ],
        )

    def entities(self) -> list[dict[str, Any]]:
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            for path, info in self.infos.items():
                (data / path).parent.mkdir(parents=True, exist_ok=True)
                (data / path).write_text(json.dumps(info), encoding="utf-8")
            reader = CaptureReader(
                data=data, capture_id=CAPTURE, project_id=PROJECT, url=HOME, ids=self.ids, tmp=data
            )
            return [*VideoEntities(reader).all(self.lists, self.videos)]

    def write(self, storage: Path, **more: Any) -> Path:
        """Write the capture and put it into the catalog."""
        entities = more.pop("entities", None)
        return write_capture(
            storage,
            self.files,
            self.entities() if entities is None else entities,
            url=HOME,
            resource_type="video",
            strategy="video.ytdlp",
            **more,
        )


__all__ = ["CLIP", "HOME", "HOST", "ROLLING", "SUBRIP", "TALK", "WORDS", "Clips"]
