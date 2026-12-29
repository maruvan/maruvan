"""Strategy telegram.channel.preview on a fake web preview (catalog 1.5, AC-07)."""

from __future__ import annotations

import gzip
import json
from collections import Counter
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
import telegram_fixture as tg
from chats_fixture import Preview
from http_server import Handler, serve
from maruvan_core.exitcodes import ExitCode
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.htmltree import parse, sanitize
from maruvan_strategies.telegram import preview
from maruvan_strategies.telegram.parse import channel_ref, count, parse_feed
from maruvan_strategies.telegram.preview import TelegramChannelPreview, TelegramPreviewOptions

FAST = "network:\n  per_host_rps: 1000\n"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project(tmp_path: Path, url: str, options: str = "") -> Path:
    path = tmp_path / "channel.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: archive-test\ntitle: Archive Test\n'
        f"description: Telegram test.\ntarget:\n  url: {url}\n  type: telegram.channel\n{FAST}"
        "strategy:\n  id: telegram.channel.preview\n  options:\n    page_delay: 0\n" + options,
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path) -> RunResult:
    return run_project(
        RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0, http_retries=1)
    )


def messages(capture: Path) -> list[dict[str, Any]]:
    text = (capture / "data/raw/telegram_preview/messages.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def warc_uris(capture: Path) -> dict[str, str]:
    found = {}
    for warc in (capture / "data/web/archive").glob("*.warc.gz"):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                if record.rec_type in ("response", "revisit"):
                    uri = record.rec_headers.get_header("WARC-Target-URI")
                    found[uri.split("/", 3)[-1]] = record.rec_type
    return found


@pytest.fixture(scope="module")
def full(tmp_path_factory: pytest.TempPathFactory, base_url: str) -> RunResult:
    tmp_path = tmp_path_factory.mktemp("tg")
    return run(project(tmp_path, f"{base_url}/{tg.CHANNEL}"), tmp_path)


def test_ac_07_messages_media_and_web_copy(full: RunResult) -> None:
    # the preview does not give a large video and a document: partial, with the way out
    assert full.exit_code == ExitCode.PARTIAL
    assert "telegram.channel.mtproto" in (full.message or "")
    capture = full.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()

    saved = messages(capture)
    assert [m["id"] for m in saved] == tg.IDS  # all pages, gaps of deleted messages kept
    by_id = {m["id"]: m for m in saved}
    assert by_id[2]["text"].startswith(tg.SECRET_TEXT) and "вторая строка" in by_id[2]["text"]
    assert by_id[1]["service"] and by_id[12]["edited"]
    assert by_id[5]["forwarded_from"]["name"] == "Other Source"
    assert by_id[9]["reply_to"]["id"] == 3
    assert by_id[15]["link_preview"]["title"] == "Статья"
    assert [o["text"] for o in by_id[33]["poll"]["options"]] == ["Всё", "Главное"]
    assert by_id[40]["signature"] == "Редактор" and by_id[40]["views_count"] == 1200
    assert by_id[20]["unavailable_media"][0]["label"] == "Please open Telegram to view this post"
    assert by_id[25]["unavailable_media"][0]["type"] == "document"
    assert by_id[tg.UNSUPPORTED]["unavailable_media"] == [
        {"type": "unsupported", "label": "This media is not supported in the widget"}
    ]

    # media files next to the messages, also in WARC
    data = capture / "data"
    assert (data / "media/7/1-photo.jpg").read_bytes() == tg.PNG
    assert (data / "media/7/2-photo.jpg").exists()
    assert (data / "media/10/1-video.mp4").read_bytes() == tg.MP4
    assert by_id[7]["files"][1]["path"] == "data/media/7/2-photo.jpg"

    channel = json.loads((data / "raw/telegram_preview/channel.json").read_text(encoding="utf-8"))
    assert channel["title"] == "Archive Test" and channel["subscribers"] == 1234
    assert channel["preview"]["counters"]["photos"] == "4"

    # the web copy: channel page, every feed page, styles, scripts, fonts, images
    uris = warc_uris(capture)
    for path in (
        tg.CHANNEL,
        f"s/{tg.CHANNEL}",
        *(f"s/{tg.CHANNEL}?before={before}" for before in tg.BEFORES),
        "tgassets/widget.css?1",
        "tgassets/font.woff2",
        "tgassets/widget.js?2",
        "tgmedia/avatar.jpg",
        "tgmedia/thumb-10.jpg",
        "tgmedia/preview-15.jpg",
        "tgmedia/video-10.mp4",
        "robots.txt",
    ):
        assert path in uris, path
    pages = (data / "web/pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    assert tg.BEFORES == [25, 3]
    assert len(pages) == 1 + 4  # header line, the channel page and three feed pages
    package = json.loads((data / "web/datapackage.json").read_text(encoding="utf-8"))
    assert package["mainPageUrl"].endswith(f"/s/{tg.CHANNEL}")

    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["coverage"]["messages"] == len(tg.IDS)
    assert manifest["coverage"]["media_unavailable"]["first_ids"] == [20, 25, tg.UNSUPPORTED]
    assert manifest["stats"]["entities"] == {"channel": 1, "media": 6, "message": len(tg.IDS)}


def test_a_hidden_block_is_not_missing_media(tmp_path: Path, base_url: str) -> None:
    # 2026-03-06 has only posts with the block that Telegram hides: custom emoji and stickers
    options = "    date_from: 2026-03-06\n    date_to: 2026-03-06\n"
    result = run(project(tmp_path, f"{base_url}/{tg.CHANNEL}", options), tmp_path)
    assert result.exit_code == ExitCode.OK, result.message
    assert result.capture_dir and result.manifest
    assert result.manifest["status"] == "complete"
    assert result.manifest["coverage"]["complete"] is True
    assert result.manifest["coverage"]["media_unavailable"] == {"messages": 0, "first_ids": []}
    by_id = {m["id"]: m for m in messages(result.capture_dir)}
    assert list(by_id) == [26, 27, 28, 29]
    assert by_id[tg.EMOJI]["text"] == "Сила 💪"
    assert not any(m["unavailable_media"] for m in by_id.values())
    # the stickers are files of the capture, the animated one too
    media = result.capture_dir / "data/media"
    assert (media / f"{tg.STICKER}/1-sticker.webp").read_bytes() == tg.WEBP
    assert (media / f"{tg.ANIMATED}/1-sticker.tgs").read_bytes() == tg.TGS


def test_an_unsupported_post_makes_the_capture_partial(tmp_path: Path, base_url: str) -> None:
    options = "    date_from: 2026-03-06\n    date_to: 2026-03-07\n"
    result = run(project(tmp_path, f"{base_url}/{tg.CHANNEL}", options), tmp_path)
    assert result.exit_code == ExitCode.PARTIAL and result.manifest
    assert result.manifest["coverage"]["media_unavailable"] == {
        "messages": 1,
        "first_ids": [tg.UNSUPPORTED],
    }


BLOCK = (
    "<div class='message_media_not_supported_wrap'><div class='message_media_not_supported'>"
    "<div class='message_media_not_supported_label'>Please open Telegram</div></div></div>"
)
HIDDEN = f"<div class='media_not_supported_cont'>{BLOCK}</div>"
STICKER = "<div class='tgme_widget_message_sticker_wrap media_supported_cont'>{}</div>" + HIDDEN


@pytest.mark.parametrize(
    ("shown", "body", "media", "unavailable"),
    [
        ("", BLOCK, [], ["unsupported"]),
        ("", HIDDEN, [], []),
        # the text of an album has the block inside the part that a browser shows
        (
            "",
            "<div class='media_supported_cont'><div class='tgme_widget_message_one_media "
            f"js-message_media'>{HIDDEN}</div></div>",
            [],
            [],
        ),
        # the page itself says that the block is to be seen
        (" media_not_supported", HIDDEN, [], ["unsupported"]),
        ("", f"<div class='media_not_supported'>{HIDDEN}</div>", [], ["unsupported"]),
        # a hidden block beside a file that the preview does not give
        (
            "",
            f"<a class='tgme_widget_message_video_player'>{BLOCK}</a>{HIDDEN}",
            [],
            ["video"],
        ),
        (
            "",
            STICKER.format(
                "<i class='tgme_widget_message_videosticker js-videosticker'>"
                "<video src='/s.webm'><img src='data:image/png;base64,AA'></video></i>"
            ),
            ["https://t.me/s.webm"],
            [],
        ),
        # only the outline of a sticker
        (
            "",
            STICKER.format(
                "<i class='tgme_widget_message_sticker js-sticker_image' "
                "style=\"background-image:url('data:image/svg+xml;base64,AA')\"></i>"
            ),
            [],
            ["sticker"],
        ),
    ],
)
def test_which_blocks_say_that_media_is_missing(
    shown: str, body: str, media: list[str], unavailable: list[str]
) -> None:
    [message] = parse_feed(
        f"<div class='tgme_widget_message text_not_supported_wrap{shown}' data-post='a/1'>"
        f"<div class='tgme_widget_message_bubble'>{body}</div></div>",
        "https://t.me/s/a",
    ).messages
    assert [item["url"] for item in message["media"]] == media
    assert [item["type"] for item in message["unavailable_media"]] == unavailable


def test_entities_are_linked(full: RunResult) -> None:
    capture = full.capture_dir
    assert capture is not None
    found = entities(capture)
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    channel = next(e for e in found if e["kind"] == "channel")
    assert channel["native_id"] == tg.CHANNEL and channel["url"] == f"https://t.me/{tg.CHANNEL}"
    by_native = {e["native_id"]: e for e in found}
    post = by_native[f"{tg.CHANNEL}/7"]
    assert post["parent_id"] == channel["id"] and post["url"] == f"https://t.me/{tg.CHANNEL}/7"
    photos = [by_native[f"{tg.CHANNEL}/7/{n}"] for n in (1, 2)]
    assert [a["entity_id"] for a in post["attachments"]] == [p["id"] for p in photos]
    assert photos[0]["file"]["path"] == "data/media/7/1-photo.jpg"
    reply = by_native[f"{tg.CHANNEL}/9"]
    assert reply["reply_to_id"] == by_native[f"{tg.CHANNEL}/3"]["id"]
    sanitized = by_native[f"{tg.CHANNEL}/2"]["content_html"]
    assert "<i>курсив</i>" in sanitized and "onclick" not in sanitized and "script" not in sanitized
    assert by_native[f"{tg.CHANNEL}/40"]["metrics"] == {"views": 1200}
    assert by_native[f"{tg.CHANNEL}/3"]["created_at"] == "2026-03-01T11:15:00+00:00"


def test_max_messages_takes_the_newest(tmp_path: Path, base_url: str) -> None:
    result = run(
        project(tmp_path, f"{base_url}/s/{tg.CHANNEL}", "    max_messages: 25\n"), tmp_path
    )
    assert result.exit_code == ExitCode.PARTIAL and result.capture_dir
    assert [m["id"] for m in messages(result.capture_dir)] == tg.IDS[-25:]
    assert result.manifest and result.manifest["coverage"]["stopped_by"] == "max_messages"
    # media of messages beyond the limit are not fetched, not even for the web copy
    uris = warc_uris(result.capture_dir)
    assert "tgmedia/photo-7-1.jpg" not in uris and "tgmedia/video-10.mp4" not in uris
    assert "tgmedia/thumb-20.jpg" in uris  # a thumbnail of the page, small
    skipped = (result.capture_dir / "data/web/logs/skipped.tsv").read_text(encoding="utf-8")
    assert "message_not_saved" in skipped


def test_period_stops_paging(tmp_path: Path, base_url: str) -> None:
    # 2026-03-05..2026-03-07 holds messages 21..35; page 2 reaches 2026-03-01, page 3 is not
    # needed
    options = "    date_from: 2026-03-05\n    date_to: 2026-03-07\n    download_media: false\n"
    Handler.telegram_requests.clear()
    result = run(project(tmp_path, f"{base_url}/{tg.CHANNEL}", options), tmp_path)
    assert result.capture_dir
    assert [m["id"] for m in messages(result.capture_dir)] == [n for n in tg.IDS if 21 <= n <= 35]
    assert f"/s/{tg.CHANNEL}?before={tg.BEFORES[-1]}" not in Handler.telegram_requests
    assert not (result.capture_dir / "data/media").exists()
    skipped = (result.capture_dir / "data/web/logs/skipped.tsv").read_text(encoding="utf-8")
    assert "download_media" in skipped  # photos of the feed are left out of the web copy too


def test_closed_preview_needs_an_account(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/closedchan"), tmp_path)
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "telegram.channel.mtproto" in (result.message or "")


def test_rate_limit_is_blocked(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/busychan"), tmp_path)
    assert result.exit_code == ExitCode.BLOCKED


def test_fr_job_07_blocked_capture_resumes(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Telegram answers the second page with 429: exit code 7 keeps the partial capture
    monkeypatch.setattr(Handler, "telegram_busy", {str(tg.BEFORES[0])})
    path = project(tmp_path, f"{base_url}/{tg.CHANNEL}")
    result = run(path, tmp_path)
    assert result.exit_code == ExitCode.BLOCKED
    assert result.capture_dir is None
    captures = Storage(tmp_path / "storage").project_dir("default", "archive-test") / "captures"
    [partial] = captures.glob("*.partial")
    assert (partial / "maruvan-resume.json").exists()

    # the block is over: the same command continues the same capture
    monkeypatch.setattr(Handler, "telegram_busy", set())
    Handler.telegram_requests.clear()
    result = run(path, tmp_path)
    assert result.exit_code == ExitCode.PARTIAL, result.message  # as a full run: media
    assert result.capture_dir and result.capture_dir.name == partial.name.removesuffix(".partial")
    assert f"/s/{tg.CHANNEL}" not in Handler.telegram_requests  # page 1 was not fetched again
    assert [m["id"] for m in messages(result.capture_dir)] == tg.IDS
    bagit.Bag(str(result.capture_dir)).validate()


def test_missing_channel(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/nochannel"), tmp_path)
    assert result.exit_code == ExitCode.UNAVAILABLE


def test_fr_job_06_resume_after_interruption(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = preview.PreviewCapture._page
    calls = {"n": 0}

    async def interrupted(self: preview.PreviewCapture, package: Any, cursor: str) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt  # Ctrl+C on the second page
        await original(self, package, cursor)

    monkeypatch.setattr(preview.PreviewCapture, "_page", interrupted)
    path = project(tmp_path, f"{base_url}/{tg.CHANNEL}")
    with pytest.raises(KeyboardInterrupt):
        run(path, tmp_path)
    monkeypatch.setattr(preview.PreviewCapture, "_page", original)
    Handler.telegram_requests.clear()
    result = run(path, tmp_path)
    assert result.capture_dir
    assert f"/s/{tg.CHANNEL}" not in Handler.telegram_requests  # page 1 was not fetched again
    assert [m["id"] for m in messages(result.capture_dir)] == tg.IDS
    bagit.Bag(str(result.capture_dir)).validate()


def is_interrupted(
    capture: Callable[[], object], kind: str, turn: int, *, answered: bool = False
) -> bool:
    """Ctrl+C at a file of this kind, before the request or when the answer is in WARC already;
    ``False`` when the capture has fewer files and ends."""
    original = preview.PreviewCapture.fetch
    files = 0

    async def fetch(self: preview.PreviewCapture, url: str, what: str, *rest: Any) -> Any:
        nonlocal files
        files += what == kind and not url.endswith("/robots.txt")
        stop = what == kind and files == turn
        if stop and not answered:
            raise KeyboardInterrupt
        result = await original(self, url, what, *rest)
        if stop:
            raise KeyboardInterrupt
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(preview.PreviewCapture, "fetch", fetch)
        try:
            capture()
        except KeyboardInterrupt:
            return True
    return False


def kept(capture: Path) -> dict[str, Any]:
    """What a capture has, without the places in WARC and the ids that are new in each one."""
    checked = gzip.decompress((capture / "data/normalized/checked.jsonl.gz").read_bytes())
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    files = [path for path in (capture / "data/media").rglob("*") if path.is_file()]
    rows = messages(capture)
    for row in rows:
        for file in row["files"]:
            if file is not None:
                file.pop("warc", None), file.pop("offset", None)
    return {
        "files": {path.relative_to(capture).as_posix(): path.read_bytes() for path in files},
        "messages": rows,
        "media": {e["native_id"]: e["file"] for e in entities(capture) if e["kind"] == "media"},
        "checked": [json.loads(line) for line in checked.splitlines()],
        "web": set(warc_uris(capture)),
        "status": manifest["status"],
        "coverage": manifest["coverage"],
    }


@pytest.mark.parametrize("answered", [False, True], ids=["before", "after"])
@pytest.mark.parametrize(
    ("kind", "options"),
    [
        ("media", ""),
        ("requisite", ""),
        ("requisite", "    download_media: false\n"),
        ("media", "    max_messages: 25\n"),
        ("media", "    date_from: 2026-03-01\n    date_to: 2026-03-02\n"),
    ],
)
def test_fr_job_06_interrupted_at_every_file(
    tmp_path: Path, base_url: str, kind: str, options: str, answered: bool
) -> None:
    """A resumed capture has what one has that was not interrupted, and asks for no file twice."""

    def capture(name: str) -> RunResult:
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        return run(project(folder, f"{base_url}/{tg.CHANNEL}", options), folder)

    whole = capture("whole").capture_dir
    assert whole is not None
    turn = 1
    while True:
        Handler.telegram_requests.clear()
        name = str(turn)
        if not is_interrupted(partial(capture, name), kind, turn, answered=answered):
            break
        result = capture(name)
        assert result.capture_dir is not None, result.message
        assert kept(result.capture_dir) == kept(whole), f"interrupted at {kind} {turn}"
        asked = Counter(url for url in Handler.telegram_requests if url.startswith("/tg"))
        # the answer that came just before the interruption was not in the state yet
        assert sum(asked.values()) - len(asked) == int(answered)
        turn += 1
    assert turn > 2


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Preview]:
    source = Preview(tmp_path)
    with source.serve(monkeypatch):
        source.put(*range(1, 11))
        source.photos = {3, 5, 7, 9}
        yield source


def photos(source: Preview) -> dict[str, bytes]:
    folder = source.capture_dir / "data/media"
    return {path.parent.name: path.read_bytes() for path in folder.rglob("*.jpg")}


@pytest.mark.parametrize("turn", [1, 2, 3])
def test_fr_job_06_a_file_of_two_messages_is_saved_once(web: Preview, turn: int) -> None:
    web.pictures = {5: 9}
    assert is_interrupted(web.run, "media", turn)
    assert web.run().exit_code == 0
    assert set(photos(web)) == {"3", "7", "9"}
    assert web.reasons == {"5/photo": "saved_elsewhere"}


@pytest.mark.parametrize("turn", [1, 2, 3, 4])
def test_fr_job_06_a_photo_has_another_address_later(web: Preview, turn: int) -> None:
    """What is saved is known by its message too, and the rest comes from the new address."""
    web.token = "?token=1"
    assert is_interrupted(web.run, "media", turn)
    web.token = "?token=2"
    assert web.run().exit_code == 0
    assert photos(web) == {str(n): f"photo {n}".encode() for n in web.photos}
    assert web.reasons == {}
    log = (web.capture_dir / "data/web/logs/crawl.log.tsv").read_text(encoding="utf-8")
    # a message names the address that its file came from
    rows = [row for row in messages(web.capture_dir) if row["media"]]
    asked = [line.split("\t")[5] for line in log.splitlines() if "\tmedia\t" in line]
    assert len(asked) == len(web.photos)
    named = {row["id"]: row["media"][0]["url"].split("=")[1] for row in rows}
    assert named == {n: "1" if at < turn else "2" for at, n in enumerate((9, 7, 5, 3), 1)}


@pytest.mark.parametrize("more", [3, 25])
def test_fr_job_06_new_messages_before_a_resume(web: Preview, more: int) -> None:
    """They take the place of the saved ones under ``max_messages``, or move them to a page that
    is not read any more: the photos of the saved ones are saved all the same."""
    assert is_interrupted(lambda: web.run(max_messages=6), "media", 2)
    web.put(*range(11, 11 + more))
    web.photos |= set(range(11, 11 + more))
    web.run(max_messages=6)
    assert [m["id"] for m in messages(web.capture_dir)] == [5, 6, 7, 8, 9, 10]
    assert set(photos(web)) == {"5", "7", "9"}
    assert "saved_elsewhere" not in web.reasons.values()


def test_fr_job_06_a_message_deleted_before_a_resume(web: Preview) -> None:
    assert is_interrupted(web.run, "media", 2)
    web.drop(5)
    assert web.run().exit_code == 0
    assert set(photos(web)) == {"3", "5", "7", "9"} and web.reasons == {}


def test_fr_job_06_a_message_edited_before_a_resume(web: Preview) -> None:
    """A message without its files yet is taken as it is now; the others stay as they were."""
    assert is_interrupted(web.run, "media", 2)
    web.put(m9="Edited 9", m5="Edited 5")
    assert web.run().exit_code == 0
    texts = {m["id"]: m["text"] for m in messages(web.capture_dir)}
    assert texts[9] == "Message 9" and texts[5] == "Edited 5"


CLOSED = "User-agent: *\nDisallow: /s/\n"


@pytest.mark.parametrize("turn", [1, 2, 3, 4])
def test_fr_job_06_a_feed_closed_before_a_resume(web: Preview, turn: int) -> None:
    """robots.txt closes the page that the run was interrupted at (FR-NET-06): the media of the
    messages that are saved do not need it."""
    assert is_interrupted(web.run, "media", turn)
    web.robots = CLOSED
    web.opened.clear()
    assert web.run().exit_code == ExitCode.PARTIAL
    assert web.manifest["coverage"]["stopped_by"] == "robots.txt"
    assert set(photos(web)) == {"3", "5", "7", "9"} and web.reasons == {}
    left = [f"/photo/{n}" for n in (9, 7, 5, 3)][turn - 1 :]
    assert web.opened == ["/robots.txt", *left]


@pytest.mark.parametrize("robots", [None, CLOSED], ids=["open", "closed"])
def test_fr_job_06_interrupted_after_the_feed(web: Preview, robots: str | None) -> None:
    """The feed was read to its end, and only the file of a deleted message is missing."""
    assert is_interrupted(web.run, "media", 2)
    web.drop(5)
    assert is_interrupted(web.run, "media", 3)  # 7 and 3 are on the page, 5 is not
    web.robots = robots
    web.opened.clear()
    assert web.run().exit_code == 0
    assert set(photos(web)) == {"3", "5", "7", "9"} and web.reasons == {}
    assert web.opened == ["/robots.txt", "/photo/5"]


def test_dry_run_estimate(tmp_path: Path, base_url: str) -> None:
    result = run_project(
        RunRequest(
            path=project(tmp_path, f"{base_url}/{tg.CHANNEL}"),
            storage_root=tmp_path / "s",
            dry_run=True,
        )
    )
    assert result.exit_code == 0 and result.plan
    assert result.plan["estimate"]["messages"] == 45 and result.plan["estimate"]["pages"] == 3
    assert result.plan["channel"] == "Archive Test"


def test_assess_and_links() -> None:
    def candidate(**fields: Any) -> ResourceCandidate:
        base = {
            "candidate_id": "cnd_1",
            "resource_type": "telegram.channel",
            "scope": "channel",
            "canonical_url": "https://t.me/archivetest",
            "confidence": 0.9,
        }
        return ResourceCandidate(**{**base, **fields})

    strategy = TelegramChannelPreview()
    assert strategy.assess(candidate(attributes={"preview": True})).applicable
    assert not strategy.assess(candidate(attributes={"preview": False})).applicable
    assert not strategy.assess(candidate(access={"level": "needs_auth"})).applicable
    assert channel_ref("https://telegram.me/s/durov/5") == channel_ref("https://t.me/durov")
    assert channel_ref("https://t.me/+AbCdEf") is None and channel_ref("https://t.me/c/1/2") is None
    assert count("1.53M") == 1_530_000 and count("9 014 913") == 9_014_913 and count("x") is None
    with pytest.raises(ValueError):
        TelegramPreviewOptions.model_validate({"date_from": "2026-03-07", "date_to": "2026-03-01"})


def test_sanitize_keeps_formatting_only() -> None:
    root = parse(
        "<div><b>bold</b> <a href='javascript:alert(1)' onclick='x()'>bad</a> "
        "<a href='https://ok.example/'>ok</a><img src=x onerror=y><script>alert(1)</script></div>"
    )
    div = root.find("div")
    assert div is not None
    assert sanitize(div) == (
        '<b>bold</b> <a>bad</a> <a href="https://ok.example/" rel="nofollow noopener">ok</a>'
    )
