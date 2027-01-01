"""Strategy ``video.ytdlp``: one video, a channel, what does not come, resume, the login and the
secrets in the documents of yt-dlp (ADR-0062)."""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from maruvan_core.cookies import HEADER
from maruvan_core.credentials import CREDENTIALS_ENV, CredentialStore
from maruvan_core.exitcodes import ExitCode
from maruvan_core.runner import RunResult
from maruvan_strategies.video.info import is_channel, title_of
from maruvan_strategies.video.strategy import _downloaded
from maruvan_strategies.video.ytdlp import Answer, YtDlp, environment, reason_of
from video_fixture import (
    HOST,
    JPG,
    MP4,
    SIGNED,
    VTT,
    VideoSite,
    entities,
    files_of,
    folder,
    lines,
    run,
)

CHANNEL = f"{HOST}/@night"
SECRETS = ("s3cr3t", "203.0.113.7", "c00kie", "/home/ann")


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> VideoSite:
    return VideoSite(tmp_path / "ytdlp", monkeypatch)


def reasons(result: RunResult) -> dict[str, int]:
    assert result.manifest is not None
    return {one["reason"]: one["count"] for one in result.manifest["coverage"]["skipped"]}


def everything(result: RunResult) -> bytes:
    """All the bytes of a capture, the packed files unpacked."""
    found = []
    for path in folder(result).rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            found.append(gzip.decompress(data) if path.suffix == ".gz" else data)
    return b"\n".join(found)


# --- one video -------------------------------------------------------------------------------


def test_fr_str_02_one_video(tmp_path: Path, site: VideoSite) -> None:
    url = site.video("aaaaaaaaaaa", "A talk: 1/2")
    result = run(tmp_path, url)
    assert result.exit_code == 0, result.message
    assert result.manifest is not None and result.manifest["status"] == "complete"
    assert result.manifest["coverage"]["videos"] == {"listed": 1, "saved": 1}
    versions = {one["name"]: one["version"] for one in result.manifest["software"]}
    assert (versions["yt-dlp"], versions["ffmpeg"]) == ("2026.12.12", "8.0.1")

    stem = "2026-12-02 A talk_ 1_2 [aaaaaaaaaaa]"
    assert files_of(result) == {
        f"{stem}.mp4": MP4 + b"aaaaaaaaaaa",
        f"{stem}.jpg": JPG + b"aaaaaaaaaaa",
        f"{stem}.en.vtt": VTT,
    }
    [video] = entities(result, "video").values()
    key = "youtube:aaaaaaaaaaa"
    assert (video["native_id"], video["title"], video["url"]) == (key, "A talk: 1/2", url)
    assert video["created_at"] == "2026-12-02T12:00:00Z" or video["created_at"].startswith(
        "2026-12-02"
    )
    assert video["author"] == {"native_id": "UC1", "name": "Night talks", "entity_id": None}
    assert video["metrics"] == {"views": 7, "likes": 2, "comments": 2}
    assert video["content_html"].startswith("<p>About &lt;b&gt;lamps&lt;/b&gt;<br><a href=")
    assert video["extra"]["chapters"] == [{"start": 0.0, "end": 30.0, "title": "One"}]
    media = entities(result, "media")
    assert set(media) == {f"{key}/video", f"{key}/thumbnail", f"{key}/subtitles/en"}
    assert [one["role"] for one in video["attachments"]] == ["video", "thumbnail", "subtitles"]
    film = media[f"{key}/video"]
    assert film["file"]["path"] == f"data/files/{stem}.mp4" and film["file"]["mime"] == "video/mp4"
    assert film["parent_id"] == video["id"] and film["extra"]["format"]["height"] == 1080
    comments = entities(result, "comment")
    first, reply = comments[f"{key}/comment/c1"], comments[f"{key}/comment/c1.r"]
    assert first["text"] == "Nice" and first["parent_id"] == video["id"]
    assert reply["reply_to_id"] == first["id"] and reply["extra"] == {"by_uploader": True}

    look, get = site.calls()
    assert look["url"] == url and "--yes-playlist" in look["args"]
    assert get["args"][get["args"].index("--format") + 1] == "137+140"


def test_nothing_secret_stays(tmp_path: Path, site: VideoSite) -> None:
    result = run(tmp_path, site.video("aaaaaaaaaaa"))
    found = everything(result)
    assert not [text for text in SECRETS if text.encode() in found]
    [name] = (folder(result) / "data/raw/yt-dlp/videos").iterdir()
    info = json.loads(name.read_text(encoding="utf-8"))
    assert info["formats"][0]["height"] == 1080 and info["comments"][0]["text"] == "Nice"
    assert info["webpage_url"].endswith("aaaaaaaaaaa")
    assert not {"cookies", "http_headers", "requested_formats", "original_url"} & set(info)


def test_fr_agt_07_what_is_always_off(tmp_path: Path, site: VideoSite) -> None:
    run(tmp_path, site.video("aaaaaaaaaaa"))
    for call in site.calls():
        args = call["args"]
        assert {"--ignore-config", "--no-plugin-dirs", "--no-remote-components"} <= set(args)
        assert args[args.index("--xff") + 1] == "never"
        assert not [one for one in args if one.startswith(("--exec", "--impersonate"))]
        assert args[args.index("--sleep-requests") + 1] == "0.0005"


def test_quality_sound_and_no_ffmpeg(tmp_path: Path, site: VideoSite) -> None:
    url = site.video("aaaaaaaaaaa")
    run(tmp_path, url, quality="720p", max_comments=20)
    look = site.calls()[0]["args"]
    assert look[look.index("--format-sort") + 1] == "res:720"
    assert look[look.index("--format") + 1] == "bv*+ba/b"
    assert "youtube:max_comments=20" in look
    run(tmp_path, url, quality="audio", max_comments=0)
    look = site.calls()[0]["args"]
    assert look[look.index("--format") + 1] == "ba/b" and "--write-comments" not in look
    site.without_ffmpeg()
    result = run(tmp_path, url)
    assert result.exit_code == 0
    look = site.calls()[0]["args"]
    assert look[look.index("--format") + 1] == "b" and "--ffmpeg-location" not in look


def test_automatic_subtitles_only_in_the_language_of_the_video(
    tmp_path: Path, site: VideoSite
) -> None:
    captions = {"en": [{"url": "x"}], "de-orig": [{"url": "x"}], "de": [{"url": "x"}]}
    url = site.video("aaaaaaaaaaa", subtitles={}, automatic_captions=captions, language="de")
    result = run(tmp_path, url)
    [text] = [one for one in entities(result, "media").values() if "captions" in one["native_id"]]
    assert text["native_id"] == "youtube:aaaaaaaaaaa/captions/de-orig" and text["lang"] == "de"
    assert text["extra"] == {"role": "captions"}
    # somebody made subtitles in that language
    url = site.video("bbbbbbbbbbb", automatic_captions={"en-orig": [{"url": "x"}]})
    result = run(tmp_path, url)
    assert [
        one for one in entities(result, "media") if "/subtitles/" in one or "captions" in one
    ] == ["youtube:bbbbbbbbbbb/subtitles/en"]
    result = run(tmp_path, url, subtitles=False, auto_subtitles=False)
    assert len(entities(result, "media")) == 2


def test_subtitles_that_do_not_come(tmp_path: Path, site: VideoSite) -> None:
    url = site.video("aaaaaaaaaaa")
    site.files("aaaaaaaaaaa", subs={})
    result = run(tmp_path, url)
    assert result.exit_code == ExitCode.PARTIAL
    assert result.message is not None and "subtitles or covers of 1 videos" in result.message
    line = lines(result)["youtube:aaaaaaaaaaa/subtitles/en"]
    assert (line["state"], line["reason"]) == ("present", "failed:not_received")


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ("[youtube] x: Private video. Sign in if you've been granted access", 4),
        ("[youtube] x: This video is DRM protected", 8),
        ("[youtube] x: Video unavailable. This video has been removed by the uploader", 8),
        ("[youtube] x: Sign in to confirm you\u2019re not a bot", 7),
        ("unable to download webpage: HTTP Error 429: Too Many Requests", 7),
        ("This video is not available from your location due to geo restriction", 7),
        ("unable to download webpage: The read operation timed out", 1),
        ("unable to extract title; please report this issue on https://github.com/yt-dlp", 1),
    ],
)
def test_fr_job_07_a_video_that_does_not_come(
    tmp_path: Path, site: VideoSite, said: str, code: int
) -> None:
    site.page(CHANNEL, error=said)
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == code, result.message
    assert result.capture_dir is None or not result.capture_dir.exists()


def test_reasons() -> None:
    assert reason_of("The uploader has not made this video available in your country") == (
        "geo_blocked"
    )
    assert reason_of("Join this channel to get access to members-only content") == "members_only"
    assert reason_of("Premieres in 3 hours") == "upcoming"
    assert reason_of("No video formats found!; please report this issue on") == "no_format"
    assert reason_of("[Errno 28] No space left on device") == "disk_full"
    assert reason_of("Something else") == "failed"


def test_advice_of_yt_dlp_is_not_passed_on() -> None:
    """Its options and its command for updates are not those of Maruvan."""
    report = (
        "; please report this issue on  https://github.com/yt-dlp/yt-dlp/issues?q= , filling out "
        "the appropriate issue template. Confirm you are on the latest version using  yt-dlp -U"
    )
    cause = " (caused by ProxyError('Unable to connect to proxy'))"
    answer = Answer(error=f"[youtube] x: Unable to download API page: refused{cause}{report}")
    assert answer.said == "[youtube] x: Unable to download API page: refused"
    vpn = "\nYou might want to use a VPN or a proxy server (with --proxy) to workaround."
    abroad = "[x] y: This video is not available from your location"
    answer = Answer(error=abroad + vpn)
    assert (answer.said, answer.reason) == (abroad, "geo_blocked")
    robot = "[youtube] x: Sign in to confirm you\u2019re not a bot"
    advice = ". Use --cookies-from-browser or --cookies for the authentication. See  https://a.test"
    answer = Answer(error=robot + advice)
    assert (answer.said, answer.reason) == (robot, "bot_check")


def test_yt_dlp_takes_the_same_way_as_maruvan(
    tmp_path: Path, site: VideoSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With HTTP_PROXY alone the real one would send https there too."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    proxy, other = "http://127.0.0.1:9", "http://127.0.0.1:10"
    monkeypatch.setenv("HTTP_PROXY", proxy)
    assert environment({})["HTTPS_PROXY"] == "__noproxy__"
    assert run(tmp_path, site.video("aaaaaaaaaaa")).exit_code == 0
    assert {call["proxies"]["HTTPS_PROXY"] for call in site.calls()} == {"__noproxy__"}
    monkeypatch.setenv("ALL_PROXY", other)
    assert environment({})["HTTPS_PROXY"] == other
    assert "HTTPS_PROXY" not in environment({"proxy": other}), "the tool gets that of the project"
    monkeypatch.setenv("HTTPS_PROXY", other)
    assert "HTTPS_PROXY" not in environment({})


def test_a_broadcast_that_goes_on(tmp_path: Path, site: VideoSite) -> None:
    result = run(tmp_path, site.video("aaaaaaaaaaa", live_status="is_live"))
    assert result.exit_code == ExitCode.UNAVAILABLE and "has not ended" in str(result.message)


def test_fr_tool_07_without_the_tool(tmp_path: Path, site: VideoSite) -> None:
    for path in site.bin.glob("yt-dlp*"):
        path.unlink()
    result = run(tmp_path, f"{HOST}/watch?v=aaaaaaaaaaa")
    assert result.exit_code == ExitCode.NEEDS_ACCESS
    assert "maruvan tools install yt-dlp" in str(result.message)


# --- lists -----------------------------------------------------------------------------------


def three(site: VideoSite, **fields: Any) -> None:
    for number, name in enumerate("cba"):
        site.video(name * 11, f"Talk {name}", day=3 - number)
    site.channel(CHANNEL, ["c" * 11, "b" * 11, "a" * 11], **fields)


def test_fr_str_02_a_channel(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0, result.message
    [channel] = entities(result, "channel").values()
    assert (channel["native_id"], channel["title"]) == ("youtubetab:UC1", "Night talks")
    assert channel["extra"]["items"] == [f"youtube:{name * 11}" for name in "cba"]
    videos = entities(result, "video")
    assert list(videos) == channel["extra"]["items"]
    assert {one["parent_id"] for one in videos.values()} == {channel["id"]}
    assert site.asked() == [
        "/@night",
        *("/watch?v=ccccccccccc", "get ccccccccccc"),
        *("/watch?v=bbbbbbbbbbb", "get bbbbbbbbbbb"),
        *("/watch?v=aaaaaaaaaaa", "get aaaaaaaaaaa"),
    ]
    assert result.manifest is not None
    assert result.manifest["coverage"]["checked"] == [
        {"kinds": ["playlist", "video"], "by": "listing", "of": "youtubetab:UC1"}
    ]


def test_the_tabs_of_a_channel_and_its_playlists(tmp_path: Path, site: VideoSite) -> None:
    for name in "abcd":
        site.video(name * 11, f"Talk {name}")
    playlist = f"{HOST}/playlist?list=PL1"
    site.channel(playlist, ["a" * 11, "d" * 11], number="PL1", title="Best")

    listed = {"_type": "url", "ie_key": "YoutubeTab", "id": "PL1", "url": playlist}
    site.tabs(CHANNEL, videos=["a" * 11, "b" * 11], shorts=["c" * 11, "a" * 11], playlists=[listed])
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0 and result.manifest is not None, result.message
    assert result.manifest["coverage"]["checked"] == [
        {"kinds": ["playlist", "video"], "by": "listing", "of": "youtubetab:UC1"}
    ]
    [channel] = entities(result, "channel").values()
    assert channel["native_id"] == "youtubetab:UC1" and channel["title"] == "Night talks"
    assert channel["extra"]["items"] == [
        *(f"youtube:{name * 11}" for name in "abc"),
        "youtubetab:PL1",
    ]
    [best] = entities(result, "playlist").values()
    assert best["parent_id"] == channel["id"] and best["title"] == "Best"
    parents = {one["native_id"][-1]: one["parent_id"] for one in entities(result, "video").values()}
    assert parents == {**dict.fromkeys("abc", channel["id"]), "d": best["id"]}


def test_videos_that_a_page_has_without_pages_of_their_own(tmp_path: Path, site: VideoSite) -> None:
    page = "https://news.example.org/story"
    entries = []
    for number in ("one", "two"):
        url = site.video(number, f"Clip {number}", extractor_key="Generic")
        entries.append({**site.world["pages"].pop(url)["info"], "webpage_url": page})
    site.channel(page, [], number="story", entries=entries, extractor_key="Generic")
    result = run(tmp_path, page)
    assert result.exit_code == 0, result.message
    assert set(entities(result, "video")) == {"generic:one", "generic:two"}
    numbers = [
        one["args"][one["args"].index("--playlist-items") + 1]
        for one in site.calls()
        if "--playlist-items" in one["args"]
    ]
    assert numbers == ["1", "2"]


def test_what_a_site_does_not_give_leaves_a_capture_complete(
    tmp_path: Path, site: VideoSite
) -> None:
    three(site)
    site.page(f"{HOST}/watch?v=bbbbbbbbbbb", error="[youtube] b: Private video. Sign in")
    site.page(f"{HOST}/watch?v=aaaaaaaaaaa", error="Video unavailable. It has been removed")
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0, result.message
    assert reasons(result) == {"private": 1, "gone": 1}
    found = lines(result)
    assert found["youtube:bbbbbbbbbbb"]["state"] == "present"
    assert found["youtube:aaaaaaaaaaa"]["state"] == "gone"


def test_what_fails_makes_it_partial(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    site.page(f"{HOST}/watch?v=bbbbbbbbbbb", error="Not available from your location")
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == ExitCode.PARTIAL
    assert reasons(result) == {"failed:geo_blocked": 1}


def test_fr_job_06_a_check_for_robots_stops_and_the_same_command_goes_on(
    tmp_path: Path, site: VideoSite
) -> None:
    three(site)
    good = site.world["files"]["bbbbbbbbbbb"]
    site.world["files"]["bbbbbbbbbbb"] = {"error": "Sign in to confirm you're not a bot"}
    site.save()
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == ExitCode.BLOCKED and "robot" in str(result.message)
    site.calls()
    site.world["files"]["bbbbbbbbbbb"] = good
    site.save()
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0, result.message
    calls = site.calls()
    assert [one.get("url", one.get("id")) for one in calls][:2] == [
        f"{HOST}/watch?v=bbbbbbbbbbb",
        "bbbbbbbbbbb",
    ]
    assert calls[1]["left"] == ["media.mp4.part"]  # yt-dlp goes on from there
    assert len(entities(result, "video")) == 3 and len(files_of(result)) == 9


def test_many_odd_failures_stop_and_a_new_version_asks_again(
    tmp_path: Path, site: VideoSite
) -> None:
    names = ["a" * 10 + str(number) for number in range(7)]
    for name in names:
        site.video(name)
    site.channel(CHANNEL, names)
    pages = dict(site.world["pages"])
    for name in names[:5]:
        site.page(f"{HOST}/watch?v={name}", error="unable to extract x; please report this issue")
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 1 and "maruvan tools update yt-dlp" in str(result.message)
    site.calls()
    site.world["pages"] = pages
    site.update("2026.12.30")
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0, result.message
    assert len(entities(result, "video")) == 7 and "/@night" not in site.asked()


def test_fr_job_07_a_lost_connection_keeps_the_queue(tmp_path: Path, site: VideoSite) -> None:
    names = ["a" * 10 + str(number) for number in range(6)]
    for name in names:
        site.video(name)
    site.channel(CHANNEL, names)
    pages = dict(site.world["pages"])
    for name in names[1:]:
        site.page(f"{HOST}/watch?v={name}", error="unable to download: Connection refused")
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 1, result.message
    site.world["pages"] = pages
    site.save()
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0 and len(entities(result, "video")) == 6


def test_limits(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    result = run(tmp_path, CHANNEL, max_videos=2)
    assert result.exit_code == ExitCode.PARTIAL and result.manifest is not None
    coverage = result.manifest["coverage"]
    assert (coverage["stopped_by"], coverage["videos_left"]) == ("max_videos", 1)
    assert lines(result)["youtube:aaaaaaaaaaa"]["reason"] == "limit"
    result = run(tmp_path, CHANNEL, max_total_bytes=800)
    assert result.manifest is not None
    assert result.manifest["coverage"]["stopped_by"] == "max_total_bytes"
    assert len(entities(result, "video")) == 1
    result = run(tmp_path, CHANNEL, max_file_bytes=100)
    assert result.exit_code == 0 and reasons(result) == {"max_file_bytes": 3}


def test_dates_end_each_tab_of_a_channel_on_its_own(tmp_path: Path, site: VideoSite) -> None:
    def tab(letter: str) -> list[str | dict[str, Any]]:
        names = [letter * 9 + f"{number:02}" for number in range(14)]
        for number, name in enumerate(names):
            site.video(name, day=20 if not number else 1)
        return [*names]

    site.tabs(CHANNEL, videos=tab("v"), shorts=tab("s"))
    result = run(tmp_path, CHANNEL, date_from="2026-12-10")
    assert result.exit_code == 0, result.message
    assert set(entities(result, "video")) == {"youtube:vvvvvvvvv00", "youtube:sssssssss00"}
    assert reasons(result) == {"date_from": 26}
    looks = [one for one in site.calls() if "/watch" in one.get("url", "")]
    with_comments = [one["url"][-11:] for one in looks if "--write-comments" in one["args"]]
    # only a video whose day is right is asked for its comments
    assert with_comments == ["vvvvvvvvv00", "sssssssss00"] and len(looks) == 22 + 2
    assert len(entities(result, "comment")) == 4


def test_dates_without_comments_ask_once(tmp_path: Path, site: VideoSite) -> None:
    site.video("aaaaaaaaaaa", day=20)
    site.video("bbbbbbbbbbb", day=20, comment_count=0, comments=[])
    site.channel(CHANNEL, ["aaaaaaaaaaa", "bbbbbbbbbbb"])
    run(tmp_path, CHANNEL, date_from="2026-12-10", max_comments=0)
    assert len([one for one in site.asked() if one.startswith("/watch")]) == 2
    result = run(tmp_path, CHANNEL, date_from="2026-12-10")
    assert site.asked().count("/watch?v=bbbbbbbbbbb") == 1 and result.exit_code == 0


def test_a_check_for_robots_at_the_comments_leaves_the_video_in_the_queue(
    tmp_path: Path, site: VideoSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.video("aaaaaaaaaaa", day=20)
    site.channel(CHANNEL, ["aaaaaaaaaaa"])
    look = YtDlp.look

    async def asked(self: YtDlp, *args: Any, **options: Any) -> Answer:
        if options["comments"] != 0 and "/watch" in args[2]:
            return Answer(error="[youtube] a: Sign in to confirm you\u2019re not a bot")
        return await look(self, *args, **options)

    with monkeypatch.context() as blocked:
        blocked.setattr(YtDlp, "look", asked)
        assert run(tmp_path, CHANNEL, date_from="2026-12-10").exit_code == ExitCode.BLOCKED
    result = run(tmp_path, CHANNEL, date_from="2026-12-10")
    assert result.exit_code == 0 and len(entities(result, "comment")) == 2


def test_a_list_that_was_not_read_to_its_end(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    info = site.world["pages"][CHANNEL]["info"]
    site.page(CHANNEL, info, warnings=["[youtube:tab] Incomplete data received. Giving up"])
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == ExitCode.PARTIAL and result.manifest is not None
    assert result.manifest["coverage"]["checked"] == []
    assert len(entities(result, "video")) == 3


def test_a_list_that_the_site_cuts_without_a_word() -> None:
    """Dailymotion gives 1000 videos of a user who has 150,000."""

    def whole(count: int, service: str = "DailymotionUser") -> bool:
        entries = [{"id": str(number)} for number in range(count)]
        return Answer({"_type": "playlist", "extractor_key": service, "entries": entries}).whole

    assert whole(999) and not whole(1000) and whole(1000, "YoutubeTab")


def test_an_empty_list_proves_nothing(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    site.channel(f"{HOST}/playlist?list=PL1", [], number="PL1", title="Empty")
    listed = {"_type": "url", "ie_key": "YoutubeTab", "id": "PL1"}
    listed["url"] = f"{HOST}/playlist?list=PL1"
    site.tabs(CHANNEL, videos=["aaaaaaaaaaa"], playlists=[listed])
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0 and result.manifest is not None, result.message
    [checked] = result.manifest["coverage"]["checked"]
    assert checked["of"] == "youtubetab:UC1" and checked["except"] == ["youtubetab:PL1"]


def test_fr_crw_02_a_video_at_an_internal_address(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    inner = {"_type": "url", "ie_key": "Generic", "id": "x", "url": "http://127.0.0.1/x"}
    info = site.world["pages"][CHANNEL]["info"]
    site.page(CHANNEL, {**info, "entries": [*info["entries"], inner]})
    formats = [{"format_id": "1", "url": "http://169.254.169.254/latest"}]
    site.video("ccccccccccc", formats=formats, requested_formats=formats)
    result = run(tmp_path, CHANNEL)
    assert reasons(result) == {"internal_address": 2}
    assert not [one for one in site.calls() if "127.0.0.1" in one.get("url", "")]


# --- the login -------------------------------------------------------------------------------


def test_fr_auth_11_cookies_go_only_to_their_sites(
    tmp_path: Path, site: VideoSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CREDENTIALS_ENV, str(tmp_path / "credentials"))
    export = tmp_path / "cookies.txt"
    export.write_text(
        f"{HEADER}\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tsecret-sid\n"
        ".example.org\tTRUE\t/\tTRUE\t0\tother\tsecret-other\n",
        encoding="utf-8",
    )
    CredentialStore().add_cookies("tube", export, ["www.youtube.com"])
    url = site.video("aaaaaaaaaaa")
    result = run(tmp_path, url, credentials="credentials: [cookies:tube]\n")
    assert result.exit_code == 0, result.message
    for call in site.calls():
        [cookie] = [one for one in call["cookies"].splitlines() if "\t" in one]
        assert cookie.split("\t")[0].removeprefix("#HttpOnly_") == "www.youtube.com"
        assert "secret-sid" in cookie and "secret-other" not in call["cookies"]
        if sys.platform != "win32":
            assert call["mode"] == "0o600"
        assert not Path(call["args"][call["args"].index("--cookies") + 1]).exists()
    assert b"secret-sid" not in everything(result)


# --- the dry run -----------------------------------------------------------------------------


def test_fr_str_05_a_dry_run_guesses_the_size_of_a_list(tmp_path: Path, site: VideoSite) -> None:
    three(site)
    result = run(tmp_path, CHANNEL, quality="720p", request={"dry_run": True})
    assert result.exit_code == 0, result.message
    assert site.asked() == ["/@night"]
    text = (
        json.dumps(result.document)
        if hasattr(result, "document")
        else json.dumps(vars(result), default=str)
    )
    assert '"videos": 3' in text and "guess" in text
    result = run(tmp_path, f"{HOST}/watch?v=aaaaaaaaaaa", request={"dry_run": True})
    assert '"bytes": 412' in json.dumps(vars(result), default=str)


def test_fr_str_05_the_size_of_a_video_that_the_site_does_not_give(
    tmp_path: Path, site: VideoSite
) -> None:
    """As VK Video and RuTube do: the one gives a rate, the other only the height."""

    def estimate(**one: Any) -> str:
        formats = [{"format_id": "x", "url": SIGNED, "ext": "mp4", **one}]
        url = site.video("aaaaaaaaaaa", duration=100, requested_formats=formats)
        result = run(tmp_path, url, request={"dry_run": True})
        return json.dumps(vars(result), default=str)

    assert '"bytes": 1000000' in estimate(tbr=80, height=368)
    guessed = estimate(height=2160)
    assert '"bytes": 180000000' in guessed and "a guess from the duration" in guessed


def test_a_list_that_breaks_off_before_its_first_video(tmp_path: Path, site: VideoSite) -> None:
    """yt-dlp prints an empty list then, and its error."""
    channel = site.channel(CHANNEL, [])
    site.page(CHANNEL, {**channel, "entries": [None]}, error="string indices must be integers")
    for request in ({"dry_run": True}, {}):
        result = run(tmp_path, CHANNEL, request=request)
        assert result.exit_code == ExitCode.ERROR
        assert "string indices" in str(result.message) and "tools update" in str(result.message)
    site.page(CHANNEL, channel)
    result = run(tmp_path, CHANNEL, request={"dry_run": True})
    assert "the list has no videos" in json.dumps(vars(result), default=str)
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == 0 and result.manifest is not None, "a channel without videos"
    assert result.manifest["coverage"]["checked"] == []


def test_fr_str_05_a_list_without_titles_and_durations(tmp_path: Path, site: VideoSite) -> None:
    """As Dailymotion gives one: only the name of the user and the addresses."""
    url = "https://www.dailymotion.com/night"
    entry = {"_type": "url", "ie_key": "Dailymotion", "id": "x1"}
    entry["url"] = "https://www.dailymotion.com/video/x1"
    none = dict.fromkeys(("channel", "channel_id", "title", "uploader_id"))
    service = {"extractor_key": "DailymotionUser", "entries": [entry], **none}
    site.channel(url, [], number="night", **service)
    text = json.dumps(vars(run(tmp_path, url, request={"dry_run": True})), default=str)
    assert '"title": "night"' in text and "the size is not known" in text


def test_what_is_a_channel() -> None:
    assert is_channel({"extractor_key": "TwitchVideos", "id": "night"})
    assert is_channel({"extractor_key": "VKUserVideos", "id": "-17892518_all"})
    assert not is_channel({"extractor_key": "VKUserVideos", "id": "-204353299_playlist_426"})
    assert not is_channel({"extractor_key": "RutubePlaylist", "id": "308547"})
    entries = [{"uploader": "Night talks"}, {"uploader": "Night talks"}]
    channel = {"extractor_key": "RutubeChannel", "id": "639184_videos", "entries": entries}
    assert title_of(channel) == "Night talks"
    assert title_of({**channel, "extractor_key": "RutubePlaylist"}) is None


def test_a_cover_that_was_left_is_no_video(tmp_path: Path) -> None:
    """Until the end of a run the real yt-dlp has all files as ``media.*``."""
    names = ["media.f137.mp4", "media.mp4.part", "media.en.vtt", "media.webp"]
    for name in [*names, "sub.en.vtt", "thumb.webp"]:
        (tmp_path / name).touch()
    assert list(_downloaded(tmp_path)) == ["thumb", "en"]
    (tmp_path / "media.mp4").touch()
    assert _downloaded(tmp_path)["media"].name == "media.mp4"


def test_fr_ver_04_a_video_without_its_file_is_not_deleted(tmp_path: Path, site: VideoSite) -> None:
    """Its page is there, only the file is not."""
    three(site)
    site.files("bbbbbbbbbbb", error="unable to download video data: HTTP Error 404: Not Found")
    result = run(tmp_path, CHANNEL)
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert reasons(result) == {"failed:no_file": 1}
    assert lines(result)["youtube:bbbbbbbbbbb"]["state"] == "present"
