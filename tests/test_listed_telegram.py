"""What the Telegram strategies ask about the messages that a capture does not have, and what the
history finds with it (FR-VER-04, FR-VER-05, ADR-0049)."""

from __future__ import annotations

import datetime as dt
import random
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import telegram_fake as fake
from chats_fixture import CHANNEL_ID, CHANNELS, GROUP_ID, NAME, START, Account, Channel, Preview
from chats_fixture import error as widget_error
from maruvan_core import previous
from maruvan_core.errors import ConnectionLost, StorageUnavailable
from maruvan_core.exitcodes import ExitCode
from maruvan_core.history import HistoryUnavailable
from maruvan_core.http import HttpSession
from maruvan_strategies.telegram import absent
from maruvan_strategies.telegram import preview as preview_module
from maruvan_strategies.telegram.client import ChatInfo, ChatPrivate, RateLimited, TelegramError
from maruvan_strategies.telegram.mtproto import MtprotoCapture
from maruvan_strategies.telegram.preview import PreviewCapture

PART = [{"kinds": ["message"], "of": NAME, "by": "part"}]


@pytest.fixture(params=sorted(CHANNELS))
def channel(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Channel]:
    source = CHANNELS[request.param](tmp_path)
    with source.serve(monkeypatch):
        source.put(*range(1, 31))
        yield source


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Preview]:
    source = Preview(tmp_path)
    with source.serve(monkeypatch):
        source.put(*range(1, 31))
        yield source


@pytest.fixture
def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Account]:
    source = Account(tmp_path)
    with source.serve(monkeypatch):
        source.put(*range(1, 31))
        yield source


def is_asked(channel: Channel) -> set[int]:
    """The numbers of the last questions without those of the witnesses."""
    return {number for number in channel.asked if number not in channel.messages}


# --- both strategies -------------------------------------------------------------------------


def test_fr_ver_05_exactly_what_was_deleted_is_gone(channel: Channel) -> None:
    assert channel.run().exit_code == 0
    assert channel.areas == [] and channel.asked == []  # nothing was known before
    channel.drop(1, 7, 8, 30)
    channel.put(31, m5="Another text")
    assert channel.run().exit_code == 0
    assert channel.events() == {"gone": {"1", "7", "8", "30"}, "changed": {"5"}, "new": {"31"}}
    assert channel.areas == [] and channel.there() - {NAME} == channel.there_now()
    assert set(channel.lines.values()) == {"gone"}
    assert set(channel.reasons.values()) == {absent.NO_MESSAGE}
    assert is_asked(channel) == {1, 7, 8, 30}
    channel.asked.clear()
    channel.run()
    assert channel.events() == {} and channel.asked == []  # what is gone is not asked about again


def test_fr_ver_05_a_message_that_is_not_listed_is_not_gone(channel: Channel) -> None:
    """The web preview shows an album under one number; Telegram may leave a message out of the
    history of a chat."""
    channel.run()
    channel.drop(12)
    channel.unlisted = {9, 10}
    result = channel.run()
    assert channel.events() == {"gone": {"12"}}
    assert channel.lines == {"9": "present", "10": "present", "12": "gone"}
    if isinstance(channel, Account):  # the message is not in the capture
        assert result.exit_code == ExitCode.PARTIAL and "2 messages" in str(result.message)
        assert channel.manifest["coverage"]["complete"] is False
    else:
        assert result.exit_code == 0


def test_fr_ver_05_the_witness_is_deleted_a_moment_ago(
    channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the reading and the questions the newest message is deleted too."""
    channel.run()
    channel.drop(7)
    known = absent.known_messages

    def meanwhile(*args: Any) -> absent.Known:
        found = known(*args)
        if 30 in channel.messages:
            channel.drop(30)
            if isinstance(channel, Account):
                channel.show()
        return found

    for module in ("mtproto", "preview"):
        monkeypatch.setattr(f"maruvan_strategies.telegram.{module}.known_messages", meanwhile)
    channel.run()
    assert channel.events() == {"gone": {"7"}} and channel.areas == []
    channel.run()
    assert channel.events() == {"gone": {"30"}}


@pytest.mark.parametrize("options", [{"max_messages": 10}, {"date_from": "2026-04-18"}])
def test_fr_ver_05_a_limit_leaves_older_messages_alone(
    channel: Channel, options: dict[str, Any]
) -> None:
    """A page of the preview has 20 messages, one of an account 100."""
    channel.put(*range(1, 251))
    channel.run()
    channel.drop(3, 100, 245)
    channel.run(**options)
    assert channel.areas == PART and channel.events() == {"gone": {"245"}}
    assert is_asked(channel) == {245}
    named = {int(one) for one, reason in channel.reasons.items() if reason in options}
    assert named and max(named) < 241 and named <= set(channel.messages)
    channel.run()
    assert channel.events() == {"gone": {"3", "100"}} and channel.areas == []


@pytest.mark.parametrize(
    ("count", "left"), [(13, 0), (13, 7), (20, 0), (21, 1), (25, 1), (100, 0), (101, 1)]
)
def test_fr_job_16_a_limit_that_leaves_messages_out_is_told(
    channel: Channel, count: int, left: int
) -> None:
    """Also when it is reached on the last page, which has 20 messages or 100."""
    channel.drop(*channel.messages)
    channel.put(*range(1, count + 1))
    limit = count - left
    result = channel.run(max_messages=limit)
    coverage = channel.manifest["coverage"]
    assert coverage["messages"] == limit
    if left:
        assert result.exit_code == ExitCode.PARTIAL and coverage["complete"] is False
        assert coverage["stopped_by"] == "max_messages"
        assert result.message == f"stopped at max_messages ({limit}); older messages are left"
    else:
        assert result.exit_code == 0 and coverage["complete"] is True
        assert "stopped_by" not in coverage and result.message is None


@pytest.mark.parametrize("limit", [15, 16, 17])
def test_fr_job_16_a_limit_and_a_period(channel: Channel, limit: int) -> None:
    """The first day begins with the message 15: those before it are not left out by the limit."""
    result = channel.run(max_messages=limit, date_from="2026-03-04")
    stopped = channel.manifest["coverage"].get("stopped_by")
    assert (result.exit_code, stopped) == (
        (ExitCode.PARTIAL, "max_messages") if limit < 16 else (0, None)
    )


@pytest.mark.parametrize(("limit", "partial"), [(19, True), (20, False)])
def test_fr_job_16_a_period_that_begins_with_a_page(
    channel: Channel, limit: int, partial: bool
) -> None:
    """The limit is reached at the end of a page, and only the next one tells that its messages
    are too old."""
    channel.drop(10)
    result = channel.run(max_messages=limit, date_from="2026-03-03")
    assert channel.manifest["coverage"]["messages"] == limit
    assert (result.exit_code == ExitCode.PARTIAL) is partial and (
        result.exit_code == 0
    ) is not partial


def test_fr_ver_04_messages_of_other_days_are_named(channel: Channel) -> None:
    channel.run()
    channel.drop(16)
    channel.run(date_from="2026-03-03", date_to="2026-03-05")
    assert channel.gone() == {"16"}
    named = {int(one): reason for one, reason in channel.reasons.items() if one != "16"}
    assert set(named.values()) <= {"date_from", "date_to"}
    assert all(reason == ("date_to" if one > 24 else "date_from") for one, reason in named.items())
    channel.run()
    assert channel.events() == {} and channel.there() - {NAME} == channel.there_now()


def test_fr_ver_05_the_name_belongs_to_another_channel(channel: Channel) -> None:
    channel.run()
    channel.start = START + dt.timedelta(days=100)
    if isinstance(channel, Account):
        channel.info = ChatInfo(CHANNEL_ID + 5, "channel", "Others", NAME)
    channel.drop(*range(11, 31))
    for _ in range(2):  # the capture of the other channel is not the only one
        channel.run()
        assert channel.gone() == set() and channel.areas == PART and channel.asked == []


def test_fr_ver_05_a_mass_disappearance_waits_for_the_next_capture(channel: Channel) -> None:
    channel.run()
    channel.drop(*range(1, 26))
    channel.run()
    assert channel.events() == {"missing": {str(one) for one in range(1, 26)}}
    channel.run()
    assert channel.events() == {"gone": {str(one) for one in range(1, 26)}}


def test_fr_ver_04_without_a_history_the_capture_goes_on(
    channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel.run()
    channel.drop(3)

    def broken(*args: object) -> None:
        raise HistoryUnavailable("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(previous, "open_history", broken)
        assert channel.run().exit_code == 0
    assert channel.areas == PART and channel.asked == [] and channel.events() == {}
    channel.run()
    assert channel.events() == {"gone": {"3"}}


def test_fr_job_06_a_resumed_capture_keeps_the_answers(
    channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel.run()
    channel.drop(3, 4)
    strategy = MtprotoCapture if isinstance(channel, Account) else PreviewCapture

    def interrupted(*args: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(strategy, "_finish", interrupted)
        with pytest.raises(KeyboardInterrupt):
            channel.run()
    asked = list(channel.asked)
    assert is_asked(channel) == {3, 4}
    channel.run()
    assert channel.asked == asked and channel.events() == {"gone": {"3", "4"}}


def test_fr_ver_03_the_photo_of_a_message(channel: Channel) -> None:
    """A photo that was not saved this time does not make another version of the message."""
    channel.photos = {4, 5, 6}
    channel.run()
    assert channel.lines == {}
    without = {"media_types": []} if isinstance(channel, Account) else {"download_media": False}
    channel.run(**without)
    assert channel.events() == {} and channel.areas == []
    assert set(channel.lines) == {"4/photo", "5/photo", "6/photo"}
    channel.photos = {4, 6}
    channel.run()
    assert channel.events() == {"changed": {"5"}}


@pytest.mark.parametrize("seed", range(4))
def test_fr_ver_05_no_false_deletion_in_a_random_channel(channel: Channel, seed: int) -> None:
    """Messages come and go, some are not listed, captures have limits, answers are odd."""
    chance = random.Random(seed)
    newest = 30
    for step in range(5):
        now = sorted(channel.messages)
        channel.drop(*chance.sample(now, chance.randint(0, 4)))
        newest += (more := chance.randint(0, 6))
        channel.put(*range(newest - more + 1, newest + 1))
        channel.unlisted = {one for one in channel.messages if chance.random() < 0.05}
        channel.photos = {one for one in channel.messages if chance.random() < 0.1}
        if isinstance(channel, Preview):
            odd = chance.choice([(500, ""), (200, widget_error("This channel can’t be displayed"))])
            channel.odd = lambda number, odd=odd: odd if chance.random() < 0.1 else None  # type: ignore[misc]
        elif isinstance(channel, Account):
            silent = chance.random() < 0.3
            channel.odd = lambda found, silent=silent: (  # type: ignore[misc]
                [None] * len(found) if silent else found
            )
        limits = {"max_messages": chance.randint(3, 25)} if chance.random() < 0.4 else {}
        channel.run(**limits)
        assert not channel.gone() & channel.there_now(), (seed, step)
    channel.unlisted, channel.photos = set(), set()
    channel.odd = (lambda found: found) if isinstance(channel, Account) else (lambda number: None)  # type: ignore[attr-defined]
    channel.run()
    channel.run()
    known = {one for one in channel.there() if one.isdigit()}
    assert known == channel.there_now()


# --- the web preview -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "odd",
    [
        (500, ""),
        (404, widget_error("Post not found")),
        (403, widget_error("Post not found")),
        (429, widget_error("Post not found")),
        (302, f"/{NAME}/9999?embed=1"),
        (200, ""),
        (200, widget_error("Channel with username <b>@newsroom</b> not found")),
        (200, widget_error("This channel can’t be displayed because it violated local laws.")),
        (200, "<div class='tgme_widget_message' data-post='newsroom/29'></div>"),
    ],
)
def test_fr_ver_05_a_page_that_proves_nothing(web: Preview, odd: tuple[int, str]) -> None:
    web.run()
    web.drop(3, 4)
    web.odd = lambda number: odd if number == 3 else None
    assert web.run().exit_code == 0
    assert web.gone() <= {"4"} and web.areas == PART
    web.odd = lambda number: None
    web.run()
    assert web.areas == [] and web.there() - {NAME} == web.there_now()


def test_fr_ver_05_a_preview_that_shows_nothing_proves_nothing(web: Preview) -> None:
    """All widgets say that there is no message, those of the witnesses too."""
    web.run()
    web.drop(3)
    web.odd = lambda number: (200, widget_error("Post not found"))
    web.run()
    assert web.asked == [30, 29, 28] and web.events() == {} and web.areas == PART


def test_fr_ver_04_a_capture_asks_about_a_part_of_many(
    web: Preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preview_module, "ASKED_AT_MOST", 3)
    web.run()
    web.drop(2, 4, 6, 8, 10)
    web.run()
    assert web.events() == {"gone": {"6", "8", "10"}} and web.areas == PART
    web.run()
    assert web.events() == {"gone": {"2", "4"}} and web.areas == []


def test_fr_crw_04_robots_txt_may_forbid_the_questions(web: Preview) -> None:
    web.run()
    web.drop(3)
    web.robots = f"User-agent: *\nDisallow: /{NAME}/"
    assert web.run().exit_code == 0
    assert web.asked == [] and web.events() == {} and web.areas == PART


def test_fr_ver_03_a_video_that_the_preview_no_longer_gives(web: Preview) -> None:
    web.photos = {4}
    web.run()
    web.photos, web.unavailable = set(), {4}
    web.run()
    assert web.events() == {} and web.reasons == {"4/photo": "not_in_the_preview"}
    web.photos, web.unavailable, web.broken = {4}, set(), {4}
    web.run()
    assert web.events() == {} and web.reasons == {"4/photo": "failed"}


def test_fr_sto_14_a_storage_that_goes_away_stops_the_preview(
    web: Preview, monkeypatch: pytest.MonkeyPatch
) -> None:
    web.run()
    web.drop(3)
    capture = HttpSession.capture

    async def lost_disk(self: HttpSession, url: str, **kwargs: Any) -> Any:
        if "embed=1" in url:
            raise StorageUnavailable("the disk is not connected")
        return await capture(self, url, **kwargs)

    monkeypatch.setattr(HttpSession, "capture", lost_disk)
    assert web.run().exit_code == ExitCode.UNAVAILABLE


def test_fr_ver_04_the_answers_are_in_the_package(web: Preview) -> None:
    web.run()
    web.drop(3)
    web.run()
    index = (web.capture_dir / "data/web/indexes/index.cdxj").read_text(encoding="utf-8")
    assert f"/{NAME}/3?embed=1" in index
    pages = (web.capture_dir / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    assert "embed=1" not in pages
    log = (web.capture_dir / "data/web/logs/crawl.log.tsv").read_text(encoding="utf-8")
    assert "\tcheck\t" in log


# --- a user account ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "odd",
    [
        lambda found: [None] * len(found),
        lambda found: [one for one in found if one is not None],
        lambda found: found[::-1],
        lambda found: [],
    ],
)
def test_fr_ver_05_an_answer_that_proves_nothing(account: Account, odd: Any) -> None:
    account.run()
    account.drop(3, 4)
    account.odd = odd
    assert account.run().exit_code == 0
    assert account.events() == {} and account.areas == PART
    account.odd = lambda found: found
    account.run()
    assert account.events() == {"gone": {"3", "4"}}


def test_fr_ver_05_an_answer_in_another_order(account: Account) -> None:
    """A message in the place of another one: it is not the one that is gone."""
    account.run()
    account.drop(3)
    account.unlisted = {9}
    account.odd = lambda found: [found[1], found[0], found[2]]
    account.run()
    assert account.events() == {} and account.areas == PART


@pytest.mark.parametrize(
    "problem",
    [ChatPrivate("banned"), ConnectionLost("timeout"), TelegramError("400"), RateLimited(90_000)],
)
def test_fr_ver_05_telegram_refuses_the_questions(account: Account, problem: Exception) -> None:
    """The capture is whole without the answers, so it does not wait for a day either."""
    account.run()
    account.drop(3)

    def refuse(found: object) -> Any:
        raise problem

    account.odd = refuse
    assert account.run().exit_code == 0
    assert account.events() == {} and account.areas == PART
    log = (account.capture_dir / "data/logs/maruvan.jsonl").read_text(encoding="utf-8")
    assert "it is not known whether the missing messages are deleted" in log
    assert "paused" not in log


def test_fr_job_15_a_short_flood_wait_is_waited_out(
    account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept = []

    async def no_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("maruvan_strategies.telegram.mtproto._sleep", no_sleep)
    account.run()
    account.drop(3)
    account.world.flood("get_messages", 7)
    account.run()
    assert sum(slept) == 7 and account.events() == {"gone": {"3"}}


def test_fr_sto_14_a_storage_that_goes_away_stops_the_account(account: Account) -> None:
    account.run()
    account.drop(3)

    def lost_disk(found: object) -> Any:
        raise StorageUnavailable("the disk is not connected")

    account.odd = lost_disk
    assert account.run().exit_code == ExitCode.UNAVAILABLE


def test_fr_ver_05_many_messages_are_asked_about_in_parts(account: Account) -> None:
    account.put(*range(1, 601))
    account.run()
    account.drop(*range(50, 290))
    account.world.calls.clear()
    account.run()
    assert account.world.calls.count("get_messages") == 3
    assert account.events() == {"gone": {str(one) for one in range(50, 290)}}


def test_fr_ver_05_a_history_that_is_hidden_is_not_deleted(account: Account) -> None:
    """The account joined again a supergroup that shows no older messages to new members."""
    account.info = ChatInfo(CHANNEL_ID, "supergroup", "News", NAME)
    account.run()
    account.drop(20)
    account.hidden = {CHANNEL_ID: 15}
    account.run()
    assert account.events() == {"gone": {"20"}} and account.areas == PART
    assert is_asked(account) == {20}


@pytest.mark.parametrize("kind", ["group", "user"])
def test_fr_ver_05_numbers_of_the_account_are_not_asked_about(account: Account, kind: Any) -> None:
    """In a small group and a dialog another account has other numbers for the same messages."""
    account.info = ChatInfo(CHANNEL_ID, kind, "News", NAME)
    account.run()
    assert account.areas == []
    account.drop(3)
    account.run()
    assert account.asked == [] and account.events() == {} and account.areas == PART


def test_fr_ver_05_an_incremental_capture_asks_about_what_it_reads(account: Account) -> None:
    account.run()
    account.drop(3)
    account.put(31, 32)
    account.run(incremental=True)
    assert account.asked == [] and account.events() == {"new": {"31", "32"}}
    assert account.areas == PART
    account.run()
    assert account.events() == {"gone": {"3"}}


# --- comments --------------------------------------------------------------------------------

BOTH = [{"kinds": ["message", "comment"], "of": NAME, "by": "part"}]


@pytest.fixture
def discussed(account: Account) -> Account:
    account.discuss(5, 60, 61, 62)
    account.discuss(25, 20, 71)  # 20 is a message of the channel too
    account.options["comments"] = True
    account.run()
    account.asked.clear()
    return account


def test_fr_ver_05_comments_that_were_deleted(discussed: Account) -> None:
    del discussed.comments[5][61]
    discussed.comments[25].clear()  # the post says that it has no comments, and nothing is read
    discussed.unthreaded = {62}
    discussed.run()
    assert discussed.events() == {"gone": {"5/61", "25/20", "25/71"}} and discussed.areas == []
    assert discussed.lines["5/62"] == "present"
    assert sorted(discussed.asked) == [20, 61, 62, 71, 999]


def test_fr_ver_05_comments_of_a_post_that_was_deleted(discussed: Account) -> None:
    """The discussion group keeps them."""
    discussed.drop(5)
    discussed.run()
    assert discussed.events() == {"gone": {"5"}} and discussed.areas == []
    assert {"5/60", "5/61", "5/62"} <= discussed.there()


def test_fr_ver_05_comments_that_nobody_asked_about(discussed: Account) -> None:
    del discussed.comments[5][61]
    discussed.run(comments=False)
    assert discussed.areas == PART and discussed.asked == []
    discussed.group = None  # the channel has no discussion any more
    discussed.run()
    assert discussed.areas == BOTH and discussed.asked == [] and discussed.events() == {}
    discussed.group = GROUP_ID
    discussed.run()
    assert discussed.events() == {"gone": {"5/61"}} and discussed.areas == []


def test_fr_ver_05_comments_of_posts_that_were_not_read(discussed: Account) -> None:
    discussed.put(*range(1, 251))
    discussed.run()
    del discussed.comments[5][61], discussed.comments[25][20]
    discussed.run(max_messages=10)
    assert discussed.areas == BOTH and discussed.asked == [] and discussed.events() == {}
    discussed.run()
    assert discussed.events() == {"gone": {"5/61", "25/20"}} and discussed.areas == []


def test_fr_ver_05_the_channel_has_another_discussion_group(discussed: Account) -> None:
    """The numbers of its messages say nothing of the comments in the group before."""
    discussed.comments = {}
    discussed.group = GROUP_ID + 1
    discussed.run()
    assert discussed.asked == [] and discussed.events() == {} and discussed.areas == BOTH


def test_fr_ver_05_a_group_whose_comments_nobody_saved(account: Account) -> None:
    """The channel changed its discussion group before its comments were saved."""
    account.run()
    account.group = GROUP_ID + 1
    account.discuss(5, 60, 61)
    account.run(comments=True)
    del account.comments[5][61]
    account.run(comments=True)
    assert account.events() == {"gone": {"5/61"}} and account.areas == []


def test_fr_ver_05_comments_are_known_and_messages_are_not(discussed: Account) -> None:
    discussed.drop(2)
    discussed.hidden = {CHANNEL_ID: 3}
    del discussed.comments[25][20]
    discussed.run()
    assert discussed.events() == {"gone": {"25/20"}} and discussed.areas == BOTH


def test_fr_ver_05_a_discussion_group_that_is_closed(discussed: Account) -> None:
    del discussed.comments[5][61]
    discussed.drop(3)
    show = discussed.show

    def closed() -> None:
        show()
        discussed.world.member.discard(GROUP_ID)

    discussed.show = closed  # type: ignore[method-assign]
    assert discussed.run().exit_code == 0
    assert discussed.events() == {"gone": {"3"}} and discussed.areas == BOTH
    discussed.show = show  # type: ignore[method-assign]
    discussed.hidden = {GROUP_ID: 65}
    discussed.run()
    assert discussed.events() == {} and discussed.areas == BOTH
    discussed.hidden = {}
    discussed.run()
    assert discussed.events() == {"gone": {"5/61"}}


def test_fr_ver_03_the_photo_of_a_comment(discussed: Account) -> None:
    """A comment without its photo is no other version when the photo was only left out."""
    build = fake.message

    def with_photo(chat: int, number: int, text: str = "", **fields: Any) -> Any:
        if number == 60:
            fields["media"] = fake.MediaInfo("photo", True, size=50, mime="image/jpeg")
        return build(chat, number, text, **fields)

    fake.message = with_photo
    try:
        discussed.run()
        discussed.run(media_types=["video"])
    finally:
        fake.message = build
    assert discussed.events() == {}
    assert discussed.manifest["coverage"]["checked"] == []


# --- parts ------------------------------------------------------------------------------------


def test_fr_ver_04_what_was_known_of_a_chat() -> None:
    class Captures:
        def known(self) -> Iterator[tuple[str, str]]:
            yield from [
                ("channel", NAME),
                ("media", f"{NAME}/5/1"),
                ("account", "user/5"),
                ("message", f"{NAME}/5"),
                ("comment", f"{NAME}/5/comment/60"),
            ]
            yield from extra

    extra: list[tuple[str, str]] = []
    known = absent.known_messages(Captures(), NAME)  # type: ignore[arg-type]
    assert known == absent.Known([5], [(5, 60)], False)
    for one in (
        ("message", "oldname/5"),
        ("message", f"{NAME}room/5"),
        ("message", f"{NAME}/x"),
        ("message", f"{NAME}/5/6"),
        ("message", f"{NAME}/5/x"),
        ("message", f"{NAME}/²"),
        ("comment", f"{NAME}/5/reply/60"),
    ):
        extra[:] = [one]
        assert absent.known_messages(Captures(), NAME).elsewhere is True, one  # type: ignore[arg-type]


def test_fr_ver_04_a_damaged_capture_does_not_name_a_channel(channel: Channel) -> None:
    channel.run()
    damaged = channel.project_dir / "captures" / "2020-01-01T00-00-00Z-damaged"
    shutil.copytree(channel.capture_dir, damaged)
    for path in damaged.rglob("*.json*"):
        path.chmod(0o644)
        path.write_text("[]\n", encoding="utf-8")
    channel.drop(3)
    channel.run()
    assert channel.gone() == {"3"}
