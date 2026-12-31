"""A capture of ``telegram.channel.mtproto`` that ends early and is continued: the connection goes
away or Telegram refuses at any request (FR-JOB-07), or the run is killed at any step (FR-JOB-06,
AC-04). Either way the same command gives the capture that a run without a break gives.

Nothing talks to Telegram: the client is the fake one of ``telegram_fake``.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import telegram_fake as fake
from databases import database
from maruvan_core.credentials import CREDENTIALS_ENV, CredentialStore
from maruvan_core.errors import MaruvanError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import PackageWriter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_strategies.listed import MAX_LOST
from maruvan_strategies.telegram import client as port
from maruvan_strategies.telegram import mtproto

pytest.importorskip("telethon")

from telethon import errors

from maruvan_strategies.telegram.telethon_client import _mapped


def mapped(error: Exception) -> MaruvanError:
    """An error of Telethon as the strategy gets it."""
    with pytest.raises(MaruvanError) as caught, _mapped("request"):
        raise error
    return caught.value


LOST = mapped(TimeoutError())
AWAY = mapped(ConnectionError("Connection to Telegram failed 4 time(s)"))
FAILED = mapped(errors.TimedOutError(None, "Timeout", -503))
ENDED = mapped(errors.SessionRevokedError(None))
BANNED = mapped(errors.ChannelPrivateError(None))
REFUSED = mapped(errors.LocationInvalidError(None))
NOT_FOUND = mapped(errors.ChannelInvalidError(None))
CHAT_PHOTO = "data/media/_channel/photo.jpg"


class World(fake.World):
    """The channel of ``telegram_fake``; ``broken`` is the request that never gets an answer, by
    its number in a run."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0
        self.broken: dict[int, Exception] = {}
        thread = self.chats[fake.CHANNEL_ID].comments[40]
        group = fake.ChatInfo(fake.DISCUSSION_ID, "supergroup", "Discussion")
        self.add(fake.Chat(group, fake.ChatDetails(newest_id=503), {one.id: one for one in thread}))

    def check(self, method: str) -> None:
        self.asked += 1
        super().check(method)
        if self.asked in self.broken:
            raise self.broken[self.asked]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv(CREDENTIALS_ENV, str(tmp_path / "credentials"))
    monkeypatch.setattr(mtproto, "BATCH", 20)
    fake.logged_in(CredentialStore(tmp_path / "credentials"))
    world = World()
    fake.install(monkeypatch, world)
    return world


Capture = Callable[..., RunResult]


@pytest.fixture
def capture(tmp_path: Path, world: World) -> Capture:
    """Runs the project in a storage of its own; the same name is the same storage."""

    def run(
        name: str = "storage",
        *,
        address: str = f"https://t.me/{fake.CHANNEL}",
        events: list[Any] | None = None,
        **options: Any,
    ) -> RunResult:
        chosen = {"batch_delay": 0, "comments": True, **options}
        project = tmp_path / f"{name}.yaml"
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: channel\ntitle: Channel\ndescription: Test.\n'
            f"target:\n  url: {address}\n  type: telegram.channel\n"
            "credentials: [telegram:main]\nstrategy:\n  id: telegram.channel.mtproto\n"
            f"  options: {json.dumps(chosen)}\n",
            encoding="utf-8",
        )
        world.asked = 0
        return run_project(
            RunRequest(
                path=project,
                storage_root=tmp_path / name,
                events=Emitter(events.append if events is not None else None),
            )
        )

    return run


def partials(tmp_path: Path, name: str = "storage") -> list[Path]:
    return sorted((tmp_path / name).rglob("*.partial"))


def saved(result: RunResult) -> dict[str, Any]:
    """What a capture has, without what is another in every run."""
    folder = result.capture_dir
    assert folder is not None and result.manifest is not None
    with gzip.open(folder / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entities = [json.loads(line) for line in fh]
    log = folder / "data/logs/skipped.tsv"
    skipped = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return {
        "entities": [(one["kind"], one["native_id"], one.get("content_hash")) for one in entities],
        "files": {
            path.relative_to(folder).as_posix(): path.read_bytes()
            for path in sorted((folder / "data/media").rglob("*"))
            if path.is_file()
        },
        "coverage": result.manifest["coverage"],
        "parent": result.manifest["parent_capture_id"],
        "skipped": [line.split("\t")[1:] for line in skipped],
    }


# --- the connection ---------------------------------------------------------------------------


@pytest.mark.parametrize("error", [LOST, AWAY], ids=["lost", "away"])
def test_fr_job_07_the_connection_goes_away_at_any_request(
    tmp_path: Path, world: World, capture: Capture, error: MaruvanError
) -> None:
    whole = capture("whole")
    assert whole.exit_code == 0
    requests = [name for name in world.calls if name != "disconnect"]
    assert {"iter_messages", "iter_replies", "download_media", "download_chat_photo"} <= set(
        requests
    )
    for number, name in enumerate(requests, start=1):
        world.broken = {number: error}
        first = capture(f"at-{number}")
        assert first.exit_code == error.exit_code, name
        assert first.error_class == error.error_class
        world.broken = {}
        # nothing is saved before Telegram told of the chat
        begun = name not in ("connect", "resolve", "full_info")
        assert len(partials(tmp_path, f"at-{number}")) == begun, name
        assert saved(capture(f"at-{number}")) == saved(whole), name
        assert not partials(tmp_path, f"at-{number}")


def test_fr_job_07_a_second_failure_keeps_what_the_first_run_saved(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    """Also when the second run gets no answer at all."""
    world.broken = {6: LOST}
    assert capture().exit_code == ExitCode.ERROR
    [kept] = partials(tmp_path)
    for number in (1, 2, 5):
        world.broken = {number: AWAY}
        assert capture().exit_code == ExitCode.UNAVAILABLE
        assert partials(tmp_path) == [kept]
    world.broken = {}
    result = capture()
    assert result.capture_dir == kept.with_suffix("")
    assert saved(result) == saved(capture("whole"))


def test_fr_job_07_a_download_goes_on_where_it_broke_off(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    world.half.add("download_media")
    world.fail("download_media", LOST)  # the voice message 35
    assert capture(media_concurrency=1).exit_code == ExitCode.ERROR
    world.offsets.clear()
    result = capture(media_concurrency=1)
    assert world.offsets[0] == (f"{fake.CHANNEL_ID}/35", 450)
    assert saved(result) == saved(capture("whole"))


def test_a_dry_run_without_a_connection_is_a_plan(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    capture()
    for error in (LOST, AWAY, FAILED):
        world.fail("resolve", error)
        result = run_project(
            RunRequest(path=tmp_path / "storage.yaml", storage_root=tmp_path / "s", dry_run=True)
        )
        assert result.exit_code == 0 and result.plan is not None
        assert str(error) in result.plan["warnings"]


# --- errors of Telegram -------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["iter_messages", "full_info"])
def test_fr_job_07_an_error_5xx_of_telegram_is_temporary(
    tmp_path: Path, world: World, capture: Capture, method: str
) -> None:
    world.fail(method, *([None] if method == "iter_messages" else []), FAILED)
    first = capture()
    assert first.exit_code == ExitCode.ERROR and first.error_class == "network"
    assert len(partials(tmp_path)) == (method == "iter_messages")
    assert saved(capture()) == saved(capture("whole"))


def test_fr_job_07_one_file_and_one_thread_do_not_stop_the_run(
    world: World, capture: Capture
) -> None:
    """One that Telegram never gives would stop every run."""
    world.fail("download_media", None, FAILED)
    result = capture()
    assert result.exit_code == ExitCode.PARTIAL and result.manifest is not None
    assert result.manifest["coverage"]["media"]["failed"] == 1
    world.fail("iter_replies", FAILED)
    result = capture("other")
    assert result.exit_code == ExitCode.PARTIAL and result.manifest is not None
    assert result.manifest["coverage"]["comments"]["failed_threads"] == 1
    assert result.manifest["coverage"]["messages"] == len(fake.IDS)


@pytest.mark.parametrize("concurrency", [1, 4])
def test_fr_job_07_many_files_in_a_row_are_a_matter_of_telegram(
    tmp_path: Path, world: World, capture: Capture, concurrency: int
) -> None:
    """Those that were left out before are asked for again: a voice message, the photo of a
    comment and a document, each of another batch or thread."""
    world.fail("download_media", *[FAILED] * 100)
    events: list[Any] = []
    first = capture(events=events, media_concurrency=concurrency)
    assert first.exit_code == ExitCode.ERROR and first.error_class == "network"
    assert world.calls.count("download_media") >= MAX_LOST  # and those that run beside them
    assert len(partials(tmp_path)) == 1
    world.errors.clear()
    assert saved(capture(media_concurrency=concurrency)) == saved(capture("whole"))


def test_fr_job_07_many_files_of_one_thread_are_a_matter_of_telegram(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    """The thread is not to blame, so it is not left out and the run ends."""
    photo = port.MediaInfo("photo", True, size=70, mime="image/jpeg")
    photos = [
        fake.message(fake.DISCUSSION_ID, 500 + number, "A photo", media=photo)
        for number in range(1, 9)
    ]
    world.chats[fake.CHANNEL_ID].comments[40] = photos
    world.chats[fake.DISCUSSION_ID].messages = {one.id: one for one in photos}
    world.fail("download_media", None, *[FAILED] * 100)
    first = capture(media_concurrency=1)
    assert first.exit_code == ExitCode.ERROR and first.error_class == "network"
    assert world.calls.count("iter_messages") == 1  # nothing was read after that
    world.errors.clear()
    result = capture()
    assert saved(result) == saved(capture("whole"))
    assert result.exit_code == 0


def test_fr_job_07_many_threads_in_a_row_are_a_matter_of_telegram(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    chat = world.chats[fake.CHANNEL_ID]
    for number in (2, 4, 21, 22, 38, 39):
        chat.messages[number].comments, chat.messages[number].replies = True, 1
        chat.comments[number] = [fake.message(fake.DISCUSSION_ID, 600 + number, "A comment")]
    world.fail("iter_replies", *[FAILED] * 100)
    assert capture().exit_code == ExitCode.ERROR
    assert world.calls.count("iter_replies") == MAX_LOST
    world.errors.clear()
    result = capture()
    assert saved(result) == saved(capture("whole"))
    assert result.manifest is not None
    assert result.manifest["coverage"]["comments"]["threads"] == 7


@pytest.mark.parametrize("error", [ENDED, BANNED], ids=["ended", "banned"])
def test_fr_job_07_an_access_that_ends_in_the_middle_keeps_what_is_saved(
    tmp_path: Path, world: World, capture: Capture, error: MaruvanError
) -> None:
    """The user logs in again, and the same command continues."""
    world.fail("iter_messages", None, error)
    first = capture()
    assert first.exit_code == ExitCode.NEEDS_ACCESS and first.error_class == "access"
    [kept] = partials(tmp_path)
    world.revoked.add("main")
    assert capture().exit_code == ExitCode.NEEDS_ACCESS
    assert partials(tmp_path) == [kept]
    world.revoked.clear()
    assert saved(capture()) == saved(capture("whole"))


@pytest.mark.parametrize("error", [REFUSED, NOT_FOUND], ids=["refused", "not_found"])
def test_fr_job_07_an_answer_4xx_in_the_middle_keeps_what_is_saved(
    tmp_path: Path, world: World, capture: Capture, error: MaruvanError
) -> None:
    """Also when it comes again in the next run, at the login, at the chat or at the history."""
    world.fail("iter_messages", None, error)
    first = capture()
    assert first.exit_code == error.exit_code and first.error_class == error.error_class
    [kept] = partials(tmp_path)
    for method in ("connect", "resolve", "iter_messages"):
        world.fail(method, error)
        assert capture().exit_code == error.exit_code, method
        assert partials(tmp_path) == [kept], method
    result = capture()
    assert result.capture_dir == kept.with_suffix("")
    assert saved(result) == saved(capture("whole"))


def test_fr_job_07_a_channel_that_is_deleted_before_a_resume(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    """The capture may be the only copy, so no number of runs deletes it."""
    world.fail("iter_messages", None, LOST)
    capture()
    [kept] = partials(tmp_path)
    media = {path: path.read_bytes() for path in (kept / "data/media").rglob("*.*")}
    assert media
    del world.usernames[fake.CHANNEL]
    for _ in range(2):
        gone = capture()
        assert gone.exit_code == ExitCode.UNAVAILABLE and gone.error_class == "unavailable"
        assert partials(tmp_path) == [kept]
    assert {path: path.read_bytes() for path in (kept / "data/media").rglob("*.*")} == media


@pytest.mark.parametrize("address", ["https://t.me/renamed", f"https://t.me/c/{fake.CHANNEL_ID}"])
def test_fr_job_07_a_channel_that_has_another_name(
    tmp_path: Path, world: World, capture: Capture, address: str
) -> None:
    """With its new address in the project the same capture goes on."""
    whole = saved(capture("whole"))
    world.fail("iter_messages", None, LOST)
    capture()
    [kept] = partials(tmp_path)
    world.usernames["renamed"] = world.usernames.pop(fake.CHANNEL)
    assert capture().exit_code == ExitCode.UNAVAILABLE
    result = capture(address=address)
    assert result.capture_dir == kept.with_suffix("")
    assert saved(result) == whole


def test_fr_job_06_the_address_of_another_chat_in_the_project(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    """The run stops and nothing is set aside: with the address of before it goes on."""
    whole = saved(capture("whole"))
    world.fail("iter_messages", None, LOST)
    capture()
    [kept] = partials(tmp_path)
    world.usernames["another"] = fake.GROUP_ID
    other = capture(address="https://t.me/another")
    assert other.exit_code == ExitCode.UNAVAILABLE
    assert "another chat" in str(other.message) and "--fresh" in str(other.message)
    assert partials(tmp_path) == [kept]
    assert saved(capture()) == whole


def test_fr_job_06_a_channel_that_has_another_name_before_its_package_is_closed(
    tmp_path: Path, world: World, capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything is saved, but only the strategy can say whether the new address is this chat."""
    whole = saved(capture("whole"))

    class Killed(BaseException):
        pass

    def killed(self: PackageWriter, **kwargs: Any) -> Path:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(PackageWriter, "finalize", killed)
        with pytest.raises(Killed):
            capture()
    [kept] = partials(tmp_path)
    world.usernames["renamed"] = world.usernames.pop(fake.CHANNEL)
    result = capture(address="https://t.me/renamed")
    assert result.capture_dir == kept.with_suffix("")
    assert saved(result) == whole


def test_fr_job_07_a_name_that_belongs_to_another_chat_now(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    """The messages of two chats never come into one capture."""
    whole = saved(capture("whole"))
    world.fail("iter_messages", None, LOST)
    capture()
    [kept] = partials(tmp_path)
    world.usernames[fake.CHANNEL] = fake.GROUP_ID
    other = capture()
    assert other.exit_code == ExitCode.UNAVAILABLE
    assert "another chat" in str(other.message) and "--fresh" in str(other.message)
    assert partials(tmp_path) == [kept]
    world.usernames[fake.CHANNEL] = fake.CHANNEL_ID
    assert saved(capture()) == whole


@pytest.mark.parametrize("error", [BANNED, REFUSED, NOT_FOUND])
@pytest.mark.parametrize("method", ["connect", "resolve", "full_info"])
def test_a_chat_that_was_never_there_leaves_nothing(
    tmp_path: Path, world: World, capture: Capture, method: str, error: MaruvanError
) -> None:
    world.fail(method, error)
    assert capture().exit_code == error.exit_code
    assert not partials(tmp_path)


# --- a run that is killed -----------------------------------------------------------------------


class Killed(BaseException):
    """The process ends: what was written stays, nothing else runs."""


class Dying:
    """The state database of a run that is killed after a number of writes."""

    def __init__(self, db: sqlite3.Connection, writes: int) -> None:
        self.db = db
        self.writes = writes

    def execute(self, statement: str, *values: Any) -> sqlite3.Cursor:
        done = self.db.execute(statement, *values)
        if statement.startswith(("INSERT", "UPDATE", "DELETE")):
            self.writes -= 1
            if self.writes == 0:
                raise Killed
        return done

    def close(self) -> None:
        self.db.close()


def kill_after(monkeypatch: pytest.MonkeyPatch, writes: int) -> None:
    class State(mtproto.State):
        def __init__(self, path: Path) -> None:
            super().__init__(path)
            self.db: Any = Dying(self.db, writes)

    monkeypatch.setattr(mtproto, "State", State)


@pytest.mark.parametrize("incremental", [False, True])
def test_ac_04_a_capture_that_is_killed_at_its_start(
    tmp_path: Path,
    world: World,
    capture: Capture,
    monkeypatch: pytest.MonkeyPatch,
    incremental: bool,
) -> None:
    """After every write of the state, until the first messages are saved."""
    names = ["whole", *(f"after-{writes}" for writes in range(1, 11))]
    if incremental:
        for name in names:
            assert capture(name).exit_code == 0
        chat = world.chats[fake.CHANNEL_ID]
        for number in range(46, 76):
            chat.messages[number] = fake.message(fake.CHANNEL_ID, number, f"New {number}")
    whole = saved(capture("whole", incremental=incremental))
    assert CHAT_PHOTO in whole["files"]
    assert whole["coverage"].get("min_id") == (45 if incremental else None)
    for writes, name in enumerate(names[1:], start=1):
        with monkeypatch.context() as patch, pytest.raises(Killed):
            kill_after(patch, writes)
            capture(name, incremental=incremental)
        assert len(partials(tmp_path, name)) == 1
        found = saved(capture(name, incremental=incremental))
        assert (found.pop("parent") is not None) == incremental
        assert found == {key: value for key, value in whole.items() if key != "parent"}, name


@pytest.mark.parametrize("half", [False, True])
def test_fr_job_06_an_interruption_at_the_photo_of_the_chat(
    tmp_path: Path, world: World, capture: Capture, half: bool
) -> None:
    if half:
        world.half.add("download_chat_photo")
    world.fail("download_chat_photo", RuntimeError("interrupted"))
    with pytest.raises(RuntimeError):
        capture()
    [kept] = partials(tmp_path)
    assert not (kept / CHAT_PHOTO).exists()
    result = capture()
    assert saved(result)["files"][CHAT_PHOTO] == fake.payload("avatar", 120)
    assert result.capture_dir is not None
    channel = json.loads((result.capture_dir / "data/raw/telegram/channel.json").read_text("utf-8"))
    assert channel["photo"] == CHAT_PHOTO


def test_fr_job_06_the_photo_is_asked_for_once(world: World, capture: Capture) -> None:
    world.fail("iter_messages", None, LOST)
    capture()
    capture()
    assert world.calls.count("download_chat_photo") == 1
    chat = world.chats[fake.CHANNEL_ID]
    chat.photo, chat.details.has_photo = None, False
    world.fail("iter_messages", LOST)
    capture("without")
    capture("without")
    assert world.calls.count("download_chat_photo") == 1
    chat.photo, chat.details.has_photo = b"photo", True
    world.fail("download_chat_photo", BANNED)
    world.fail("iter_messages", LOST)
    capture("refused")
    capture("refused")
    assert world.calls.count("download_chat_photo") == 2


def test_a_photo_of_the_chat_that_telegram_does_not_give_is_told(
    world: World, capture: Capture
) -> None:
    for error in (FAILED, REFUSED, BANNED):
        world.fail("download_chat_photo", error)
        events: list[Any] = []
        result = capture(events=events, media_types=[])
        assert result.exit_code == 0
        assert CHAT_PHOTO not in saved(result)["files"]
        warnings = [one["message"] for one in events if one["event"] == "warning"]
        assert any("photo of the chat" in one and str(error) in one for one in warnings)


def test_fr_job_06_a_capture_of_an_earlier_version_gets_the_photo(
    tmp_path: Path, world: World, capture: Capture
) -> None:
    """Up to 0.5 nothing in the state said that the photo was still to be asked for."""
    world.fail("iter_messages", None, LOST)
    capture()
    [kept] = partials(tmp_path)
    (kept / CHAT_PHOTO).unlink()
    with database(kept / ".tmp" / mtproto.STATE_FILE) as db:
        db.execute("DELETE FROM kv WHERE key = 'photo_asked'")
        db.execute("DELETE FROM media WHERE key = 'chat_photo'")
    db.close()
    assert saved(capture()) == saved(capture("whole"))
