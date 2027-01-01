"""Incremental captures of a channel, and what its captures say together (FR-VER-02, FR-VER-04,
AC-25, ADR-0049, ADR-0062)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from maruvan_core.chain import HELD, whole_entities
from maruvan_core.runner import RunResult
from maruvan_core.storage import Storage
from maruvan_core.timeline import project_state
from video_fixture import HOST, MP4, VideoSite, entities, files_of, folder, lines, run

CHANNEL = f"{HOST}/@night"
OLD, NEW, LAST = "a" * 11, "b" * 11, "c" * 11
CHANGES = {"request": {"mode": "incremental"}}


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> VideoSite:
    made = VideoSite(tmp_path / "ytdlp", monkeypatch)
    made.video(OLD, "Old", day=1)
    made.video(NEW, "New", day=2)
    made.channel(CHANNEL, [NEW, OLD])
    return made


def capture(directory: Path, site: VideoSite, url: str = CHANNEL, **options: Any) -> RunResult:
    site.calls()
    result = run(directory, url, **{**CHANGES, **options})
    assert result.exit_code == 0, result.message
    return result


def states(directory: Path, state: str) -> set[str]:
    storage = Storage(directory / "storage")
    project = storage.project_dir("default", "talks")
    return {one["native_id"] for one in project_state(storage, project, state=state)["items"]}


def test_fr_ver_02_only_new_videos_are_asked_for(tmp_path: Path, site: VideoSite) -> None:
    first = capture(tmp_path, site)
    assert first.manifest and first.manifest["mode"] == "full"
    site.video(LAST, "Last", day=3)
    site.channel(CHANNEL, [LAST, NEW, OLD])
    second = capture(tmp_path, site)
    assert second.manifest and second.manifest["mode"] == "incremental"
    assert site.asked() == ["/@night", f"/watch?v={LAST}", f"get {LAST}"]
    assert set(entities(second, "video")) == {f"youtube:{LAST}"}
    assert len(files_of(second)) == 3
    same = {key for key, line in lines(second).items() if line["state"] == "same"}
    # the videos with their files and comments
    assert len(same) == 2 * (1 + 3 + 2)
    whole = [one for one in whole_entities(folder(second)) if one["kind"] == "media"]
    assert len(whole) == 9
    for one in whole:
        held = Path((one.get(HELD) or {"folder": folder(second)})["folder"])
        assert (held / one["file"]["path"]).is_file()
    assert states(tmp_path, "gone") == set()


def test_fr_ver_04_an_empty_list_does_not_say_that_the_videos_are_gone(
    tmp_path: Path, site: VideoSite
) -> None:
    """An old yt-dlp may give an empty list of a channel that has videos, and no error."""
    capture(tmp_path, site)
    site.channel(CHANNEL, [])
    capture(tmp_path, site)
    assert states(tmp_path, "gone") == set()
    site.channel(CHANNEL, [NEW])
    capture(tmp_path, site)
    assert f"youtube:{OLD}" in states(tmp_path, "gone")


def test_a_video_with_another_title_keeps_its_file(tmp_path: Path, site: VideoSite) -> None:
    capture(tmp_path, site)
    site.video(NEW, "New and better", day=2)
    site.channel(CHANNEL, [NEW, OLD])
    second = capture(tmp_path, site)
    get = site.calls()[-1]
    assert get["id"] == NEW and "--skip-download" in get["args"]
    [video] = entities(second, "video").values()
    assert video["title"] == "New and better" and len(video["attachments"]) == 3
    assert files_of(second) == {}  # the cover and the subtitles have the same bytes
    assert lines(second)[f"youtube:{NEW}/video"]["state"] == "same"


def test_one_video_again(tmp_path: Path, site: VideoSite) -> None:
    url = f"{HOST}/watch?v={OLD}"
    capture(tmp_path, site, url)
    site.files(OLD, subs={"en": "WEBVTT\n\nbetter"})
    second = capture(tmp_path, site, url)
    [(name, text)] = files_of(second).items()
    assert name.endswith("-1.en.vtt") and text == b"WEBVTT\n\nbetter"  # a name of its own
    # the site gives more lines now
    taller = [{"format_id": "401", "height": 2160, "url": "https://x.example.net/"}]
    site.video(OLD, "Old", formats=taller, requested_formats=taller, height=2160)
    site.files(OLD, MP4 * 2, subs={"en": "WEBVTT\n\nbetter"})
    third = capture(tmp_path, site, url)
    [(name, film)] = files_of(third).items()
    assert name.endswith(".mp4") and film.startswith(MP4 * 2)


def test_fr_ver_04_a_video_that_left_the_channel(tmp_path: Path, site: VideoSite) -> None:
    capture(tmp_path, site)
    site.channel(CHANNEL, [NEW])
    capture(tmp_path, site)
    capture(tmp_path, site)  # two captures in a row did not find it
    assert f"youtube:{OLD}" in states(tmp_path, "gone")
    assert f"youtube:{NEW}" not in states(tmp_path, "gone")


def test_a_list_that_broke_off_proves_nothing(tmp_path: Path, site: VideoSite) -> None:
    capture(tmp_path, site)
    info = site.channel(CHANNEL, [NEW])
    site.page(CHANNEL, info, error="Unable to download API page: timed out")
    for _ in range(2):
        site.calls()
        assert run(tmp_path, CHANNEL, **CHANGES).exit_code == 3
    assert states(tmp_path, "gone") == set()


def test_fr_ver_07_a_video_that_is_closed_is_still_known(tmp_path: Path, site: VideoSite) -> None:
    capture(tmp_path, site)
    site.page(f"{HOST}/watch?v={OLD}", error="Private video")
    for _ in range(2):
        capture(tmp_path, site, request={"mode": "full"})
    assert states(tmp_path, "gone") == set()
