"""A video site for the tests of ``video.ytdlp``: a fake yt-dlp that answers from a file.

The fake is a program of its own, as the real one is. It takes the arguments that Maruvan gives,
answers about the addresses of :class:`VideoSite` and notes every call with what it could see. The
tests never run the real yt-dlp and never ask a video site.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from feed_fixture import entities, files_of, folder, rows
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, RunResult, run_project

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"v" * 400
JPG = b"\xff\xd8\xff\xe0cover"
VTT = b"WEBVTT\n\n00:01.000 --> 00:02.000\nHello\n"
HOST = "https://www.youtube.com"
SIGNED = "https://r1.example.net/videoplayback?ip=203.0.113.7&sig=s3cr3t"

FAKE = r"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
world_file = Path(os.environ["FAKE_YTDLP"])
world = json.loads(world_file.read_text(encoding="utf-8"))
if args == ["--version"]:
    print(world["version"])
    sys.exit(0)


def value(name):
    return args[args.index(name) + 1] if name in args else None


def fail(text):
    print("ERROR: " + text, file=sys.stderr, flush=True)
    sys.exit(1)


call = {"args": args, "proxies": {k: v for k, v in os.environ.items() if "PROXY" in k.upper()}}
cookies = value("--cookies")
if cookies:
    call["cookies"] = Path(cookies).read_text(encoding="utf-8")
    call["mode"] = oct(Path(cookies).stat().st_mode & 0o777)
    with open(cookies, "a", encoding="utf-8") as fh:  # as the real one does
        fh.write("# seen\n")
document = value("--load-info-json")
if document:
    info = json.loads(Path(document).read_text(encoding="utf-8"))
    assert "webpage_url" not in info, "the real one begins again there after a failure"
    call["id"] = info["id"]
    call["left"] = sorted(path.name for path in Path().iterdir())
else:
    call["url"] = args[-1]
with open(os.environ["FAKE_YTDLP_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(call) + "\n")

if document is None:
    assert args[-2] == "--" and "--dump-single-json" in args
    answer = world["pages"].get(args[-1])
    if answer is None:
        fail("Unsupported URL: " + args[-1])
    for text in answer.get("warnings", []):
        print("WARNING: " + text, file=sys.stderr)
    if answer.get("info") is not None:
        info = answer["info"]
        number = value("--playlist-items")
        if number:
            info = dict(info, entries=[info["entries"][int(number) - 1]])
        if "--write-comments" not in args:
            info = {name: one for name, one in info.items() if name != "comments"}
        print(json.dumps(info))
    if answer.get("error"):
        fail(answer["error"])
    sys.exit(0)

files = world["files"].get(info["id"], {})
if files.get("error"):
    Path("media.mp4.part").write_bytes(b"half")
    fail(files["error"])
if "--skip-download" not in args:
    print("maruvan-progress 10 NA", flush=True)
    print("maruvan-progress 412 412", flush=True)
    Path("media.mp4").write_bytes(files["media"].encode("latin-1"))
if files.get("thumb"):
    Path("thumb.jpg").write_bytes(files["thumb"].encode("latin-1"))
if "--write-subs" in args:
    for lang in {**info["automatic_captions"], **info["subtitles"]}:
        text = files.get("subs", {}).get(lang)
        if text is None:
            said = f"Unable to download video subtitles for '{lang}': HTTP Error 404: Not Found"
            if "--ignore-errors" not in args:  # as the real one
                fail(said)
            print("WARNING: " + said, file=sys.stderr)
        else:
            Path(f"sub.{lang}.vtt").write_text(text, encoding="utf-8")
"""


def install(directory: Path, name: str, source: str) -> None:
    script = directory / name
    script.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    script.chmod(0o755)
    if sys.platform == "win32":
        command = script.with_name(f"{name}.cmd")
        command.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")


class VideoSite:
    """What the fake yt-dlp answers, and what it was asked."""

    def __init__(self, directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bin = directory / "bin"
        self.bin.mkdir(parents=True)
        self.file, self.log = directory / "site.json", directory / "calls.jsonl"
        self.log.touch()
        self.world: dict[str, Any] = {"version": "2026.12.12", "pages": {}, "files": {}}
        install(self.bin, "yt-dlp", FAKE)
        install(self.bin, "ffmpeg", "print('ffmpeg version 8.0.1 Copyright (c) 2000-2026')")
        monkeypatch.setenv("PATH", str(self.bin) + os.pathsep + "/usr/bin" + os.pathsep + "/bin")
        monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(directory / "tools"))
        monkeypatch.setenv("FAKE_YTDLP", str(self.file))
        monkeypatch.setenv("FAKE_YTDLP_LOG", str(self.log))
        self.save()

    def save(self) -> None:
        self.file.write_text(json.dumps(self.world), encoding="utf-8")

    def without_ffmpeg(self) -> None:
        for path in self.bin.glob("ffmpeg*"):
            path.unlink()

    def update(self, version: str) -> None:
        """Another yt-dlp: also the file of the program is another one."""
        self.world["version"] = version
        install(self.bin, "yt-dlp", f"# {version}, built later\n{FAKE}")
        self.save()

    def page(self, url: str, info: dict[str, Any] | None = None, **answer: Any) -> None:
        self.world["pages"][url] = {"info": info, **answer}
        self.save()

    def video(self, number: str, title: str = "A talk", *, day: int = 1, **fields: Any) -> str:
        """A video with its page and its files; returns the address."""
        url = f"{HOST}/watch?v={number}"
        info = {**video_info(number, title, day), **fields}
        self.page(url, info)
        self.files(number)
        return url

    def files(self, number: str, media: bytes = MP4, **fields: Any) -> None:
        self.world["files"][number] = {
            "media": (media + number.encode()).decode("latin-1"),
            "thumb": (JPG + number.encode()).decode("latin-1"),
            "subs": {"en": VTT.decode(), "de-orig": VTT.decode() + "de"},
            **fields,
        }
        self.save()

    def channel(
        self, url: str, videos: list[str], *, number: str = "UC1", **fields: Any
    ) -> dict[str, Any]:
        """A list of videos that are there already."""
        info = {
            "_type": "playlist",
            "id": number,
            "channel_id": "UC1",
            "uploader_id": "@night",
            "channel": "Night talks",
            "title": "Night talks",
            "description": "Talks at night",
            "extractor": "youtube:tab",
            "extractor_key": "YoutubeTab",
            "webpage_url": url,
            "entries": [self.entry(one) for one in videos],
            **fields,
        }
        self.page(url, info)
        return info

    def tabs(self, url: str, **tabs: list[str | dict[str, Any]]) -> dict[str, Any]:
        """A channel with more than one tab. YouTube names it by its handle, and every tab by the
        id of the channel. ``tabs``: the videos of each, or entries."""

        def tab(name: str, entries: list[str | dict[str, Any]]) -> dict[str, Any]:
            return {
                "_type": "playlist",
                "id": "UC1",
                "channel_id": "UC1",
                "uploader_id": "@night",
                "title": f"Night talks - {name}",
                "extractor_key": "YoutubeTab",
                "webpage_url": f"{url}/{name}",
                "entries": [self.entry(one) if isinstance(one, str) else one for one in entries],
            }

        entries = [tab(name, found) for name, found in tabs.items()]
        return self.channel(url, [], number="@night", entries=entries)

    def entry(self, number: str) -> dict[str, Any]:
        url = f"{HOST}/watch?v={number}"
        known = (self.world["pages"].get(url) or {}).get("info") or {}
        return {
            "_type": "url",
            "ie_key": "Youtube",
            "id": number,
            "url": url,
            "title": known.get("title", f"Video {number}"),
            "duration": known.get("duration", 60),
        }

    def calls(self) -> list[dict[str, Any]]:
        """The calls since the last time."""
        found = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        self.log.write_text("", encoding="utf-8")
        return found

    def asked(self) -> list[str]:
        """Short: the addresses that were asked for, and the videos that were downloaded."""
        return [
            one["url"].removeprefix(HOST) if "url" in one else f"get {one['id']}"
            for one in self.calls()
        ]


def video_info(number: str, title: str, day: int) -> dict[str, Any]:
    """The document of a video, with everything that must not stay."""
    picture = {
        "format_id": "137",
        "url": SIGNED,
        "ext": "mp4",
        "height": 1080,
        "width": 1920,
        "filesize": 400,
        "http_headers": {"User-Agent": "x"},
        "cookies": "SID=c00kie",
    }
    sound = {"format_id": "140", "url": SIGNED, "ext": "m4a", "filesize_approx": 12}
    return {
        "_type": "video",
        "id": number,
        "title": title,
        "description": "About <b>lamps</b>\nhttps://example.org/lamps\n\nBye",
        "extractor": "youtube",
        "extractor_key": "Youtube",
        "webpage_url": f"{HOST}/watch?v={number}",
        "original_url": f"{HOST}/watch?v={number}&t=1",
        "timestamp": 1796212800 + (day - 1) * 86400,  # 2026-12-02
        "upload_date": f"202612{day + 1:02}",
        "duration": 61,
        "channel": "Night talks",
        "channel_id": "UC1",
        "view_count": 7,
        "like_count": 2,
        "comment_count": 2,
        "language": "en",
        "tags": ["lamps"],
        "live_status": "not_live",
        "chapters": [{"start_time": 0.0, "end_time": 30.0, "title": "One"}],
        "thumbnail": "https://i.example.net/1.jpg",
        "thumbnails": [{"url": "https://i.example.net/1.jpg", "id": "0"}],
        "formats": [picture, sound],
        "requested_formats": [picture, sound],
        "format_id": "137+140",
        "height": 1080,
        "width": 1920,
        "vcodec": "avc1",
        "acodec": "mp4a",
        "subtitles": {"en": [{"ext": "vtt", "url": SIGNED}], "live_chat": [{"url": SIGNED}]},
        "automatic_captions": {"ru": [{"ext": "vtt", "url": SIGNED}]},
        "cookies": "SID=c00kie",
        "http_headers": {"Cookie": "SID=c00kie"},
        "filename": "/home/ann/x.mp4",
        "_filename": "/home/ann/x.mp4",
        "comments": [
            {"id": "c1", "text": "Nice", "author": "@bo", "author_id": "UCb", "parent": "root"},
            {
                "id": "c1.r",
                "text": "Thanks",
                "author": "@night",
                "author_id": "UC1",
                "parent": "c1",
                "author_is_uploader": True,
                "like_count": 1,
                "timestamp": 1796212900,
            },
        ],
    }


def write_project(
    directory: Path, url: str, network: str = "", credentials: str = "", **options: Any
) -> Path:
    directory.mkdir(exist_ok=True)
    path = directory / "talks.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: talks\ntitle: Talks\ndescription: Videos.\n'
        f"target:\n  url: {url}\n{credentials}network:\n  per_host_rps: 2000\n{network}"
        f"strategy:\n  id: video.ytdlp\n  options: {json.dumps(options)}\n",
        encoding="utf-8",
    )
    return path


def run(
    directory: Path,
    url: str,
    *,
    events: list[dict[str, Any]] | None = None,
    network: str = "",
    credentials: str = "",
    request: dict[str, Any] | None = None,
    **options: Any,
) -> RunResult:
    return run_project(
        RunRequest(
            path=write_project(directory, url, network, credentials, **options),
            storage_root=directory / "storage",
            events=Emitter(events.append if events is not None else None),
            http_backoff=0.0,
            **(request or {}),
        )
    )


def lines(result: RunResult) -> dict[str, dict[str, Any]]:
    """What the capture checked and did not save, by ``native_id``."""
    path = folder(result) / "data/normalized/checked.jsonl.gz"
    return {line["native_id"]: line for line in rows(path)} if path.exists() else {}


__all__ = [
    "HOST",
    "JPG",
    "MP4",
    "VTT",
    "VideoSite",
    "entities",
    "files_of",
    "folder",
    "lines",
    "rows",
    "run",
    "video_info",
    "write_project",
]
