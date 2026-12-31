"""Versions and deletions of a project, found from its captures (ADR-0049).

FR-VER-03 (versions), FR-VER-04 (what a capture checked), FR-VER-05 (deletions), FR-VER-07
(mass disappearance), AC-24."""

from __future__ import annotations

import random
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from databases import database
from history_fixture import Past, file, folder, line, listing, page, span
from maruvan_core.errors import UsageError
from maruvan_core.history import (
    HistoryUnavailable,
    forget_history,
    forget_others,
    history_paths,
    open_history,
)

SITE = "https://example.org/"


@pytest.fixture
def past(tmp_path: Path) -> Past:
    return Past(tmp_path / "storage")


# --- versions ---------------------------------------------------------------------------


def test_fr_ver_03_a_version_is_what_a_reader_sees(past: Past) -> None:
    first = past.capture([page("a", "one"), page("b", "one"), page("c", "one")])
    second = past.capture(
        [page("a", "one", noise="token=2"), page("b", "two"), page("c", " one\n "), page("d")]
    )
    assert past.changes(first) == {"new": 3}
    assert past.changes(second) == {"new": 1, "changed": 1}
    assert past.events("page", "b") == ["new", "changed"]
    assert past.events("page", "a") == ["new"]


def test_fr_ver_03_views_and_reactions_are_no_version(past: Past) -> None:
    past.capture([page("m/1", metrics={"views": 5}, noise="views=5", kind="message")])
    second = past.capture([page("m/1", metrics={"views": 9}, noise="views=9", kind="message")])
    assert past.changes(second) == {}


def test_fr_ver_03_another_text_from_the_same_bytes_is_no_version(past: Past) -> None:
    """A newer normalizer reads more out of the page that did not change."""
    before = page("a", "one")
    past.capture([before], maruvan="0.4.1")
    second = past.capture([{**before, "text": "one, read better"}], maruvan="0.5.0")
    third = past.capture([page("a", "three")], maruvan="0.5.0")
    assert past.changes(second) == {} and past.changes(third) == {"changed": 1}


def test_fr_ver_03_a_renamed_file_is_a_version(past: Past) -> None:
    """A cloud keeps the id of a file that is renamed, and its bytes are the same."""
    past.capture([file("#id=1", title="draft.doc"), folder("#id=2", title="Old")])
    second = past.capture([file("#id=1", title="final.doc"), folder("#id=2", title="New")])
    third = past.capture([file("#id=1", title="as another version reads it")], maruvan="0.6.0")
    assert past.changes(second) == {"changed": 2}
    assert past.changes(third) == {}


def test_fr_ver_03_only_what_both_captures_have_is_compared(past: Past) -> None:
    """A file that was too large before and is saved now did not change; one that was only
    listed twice changed when the source says something else of it."""
    past.capture([file("a", None, listed="1"), file("b", None, listed="1"), file("c", "one")])
    second = past.capture(
        [file("a", "one"), file("b", None, listed="2"), file("c", None, listed="9")]
    )
    third = past.capture([file("a", "two"), file("b", "one"), file("c", "one")])
    fourth = past.capture([file("c", "two")])
    assert past.changes(second) == {"changed": 1}  # b
    assert past.changes(third) == {"changed": 1}  # a
    assert past.changes(fourth) == {"changed": 1}  # c, against the first capture
    assert past.events("file", "a") == ["new", "seen", "changed"]


def test_fr_ver_03_a_listed_file_is_compared_with_the_listing_before(past: Past) -> None:
    past.capture([file("a", None, listed="1")])
    past.capture([file("a", "one")])
    third = past.capture([file("a", None, listed="2")])
    fourth = past.capture([file("a", None, listed="3")])
    assert past.changes(third) == {} and past.changes(fourth) == {"changed": 1}


def test_fr_ver_03_entities_with_one_native_id_are_a_set(past: Past) -> None:
    """Copies of a message in two folders of a mailbox."""
    one, two = page("<id>", "one", kind="message"), page("<id>", "two", kind="message")
    past.capture([one, two])
    second = past.capture([two, one, page("<other>", kind="message")])
    third = past.capture([one, page("<id>", "three", kind="message")])
    assert past.changes(second) == {"new": 1} and past.changes(third) == {"changed": 1}


def test_fr_ver_03_another_photo_is_another_version_of_the_message(past: Past) -> None:
    def message(*photos: str, **fields: Any) -> list[dict[str, Any]]:
        media = [file(name, name, kind="media", parent="m/1") for name in photos]
        return [page("m/1", kind="message", attachments=photos, **fields), *media]

    past.capture(message("p1", "p2"), areas=[])
    second = past.capture(message("p1"), [line("media", "p2", "present", "error")], [])
    third = past.capture(message("p1"), areas=[])
    fourth = past.capture(message("p1", "p3"), areas=[])
    assert past.changes(second) == {}  # it is there, only not saved
    assert past.changes(third) == {"changed": 1}
    assert past.changes(fourth) == {"new": 1, "changed": 1}
    fifth = past.capture(message())  # does not say what it left out
    assert past.changes(fifth) == {}


def test_fr_ver_03_a_photo_that_an_earlier_version_did_not_save_is_no_change(past: Past) -> None:
    """The capture before does not say what it left out, so nobody knows if the photo is new."""
    past.capture([page("m/1", kind="message")])
    second = past.capture(
        [page("m/1", kind="message", attachments=["p"]), file("p", kind="media", parent="m/1")],
        areas=[],
    )
    assert past.changes(second) == {"new": 1}


def post(*pictures: str) -> list[dict[str, Any]]:
    return [page("p/1", kind="post", attachments=pictures)]


PICTURES = [file(name, name, kind="media") for name in ("one", "two")]
"""Of a site: they are there whether a post shows them or not."""


def test_fr_ver_03_another_picture_of_those_that_were_there(past: Past) -> None:
    past.capture([*post("one"), *PICTURES], areas=[])
    second = past.capture([*post("two"), *PICTURES], areas=[])
    third = past.capture([*post("two"), PICTURES[1]], [line("media", "one", "gone", "404")], [])
    fourth = past.capture([*post(), PICTURES[1]], areas=[])
    fifth = past.capture([*post("two"), PICTURES[1]], areas=[])
    assert past.changes(second) == {"changed": 1}
    assert past.changes(third) == {"gone": 1}  # the post does not show it any more
    assert past.changes(fourth) == {"changed": 1} and past.changes(fifth) == {"changed": 1}


def test_fr_ver_03_pictures_that_did_not_change(past: Past) -> None:
    """In an incremental capture a post or a picture may have only a line."""
    whole = past.capture([*post("one"), *PICTURES], areas=[])
    kept = [same(name, whole, "media") for name in ("one", "two")]
    second = past.capture([], [same("p/1", whole, "post"), *kept], [])
    assert past.changes(second) == {}
    third = past.capture(post(), kept, [])  # shows none of them
    assert past.changes(third) == {"changed": 1}
    fourth = past.capture([], [same("p/1", third, "post"), kept[0]], [])
    fifth = past.capture([*post("two"), PICTURES[1]], kept[:1], [])
    assert past.changes(fourth) == {} and past.changes(fifth) == {"changed": 1}


# --- deletions --------------------------------------------------------------------------


def test_fr_ver_05_what_is_only_not_there_is_not_gone(past: Past) -> None:
    """The first table of ADR-0049: 404, 500, 403 and a page that lost its links."""
    past.capture([page(name) for name in ("ok", "404", "500", "403", "unlinked")], areas=[])
    second = past.capture([page("ok")], [line("page", "404", "gone", "404")], [])
    assert past.changes(second) == {"gone": 1}
    assert past.there(second) == {"ok", "500", "403", "unlinked"}
    with past.history() as history:
        found = history.entity("page", "404")
    assert found is not None and found["state"] == "gone"
    assert found["deleted_detected_at"] == "2026-01-01T02:00:00Z"
    assert found["last_seen_capture_id"] != second


def test_fr_ver_05_a_listing_proves_absence_below_its_root(past: Past) -> None:
    tree = [
        *(folder("top"), folder("top/x", parent="top"), folder("top/y", parent="top")),
        *(file("1", parent="top/x"), file("2", parent="top/x"), file("3", parent="top/y")),
        *(file("4", parent="top/y"), file("other")),
    ]
    past.capture(tree, areas=[listing("file", "folder", of="top")])
    kept = [one for one in tree if one["native_id"] in ("top", "top/x", "1")]
    second = past.capture(
        [dict(one) for one in kept],
        [line("folder", "top/y", "present", "error")],
        [listing("file", "folder", of="top", without=["top/y"])],
    )
    assert past.changes(second) == {"gone": 1}  # 2; what is below top/y was not looked at
    assert past.there(second) == {"top", "top/x", "top/y", "1", "3", "4", "other"}
    third = past.capture([dict(kept[0])], areas=[listing("file", of="top")])
    assert past.changes(third) == {"gone": 3}  # only files: the folders were not checked


def test_fr_ver_05_a_folder_in_the_native_id_is_enough(past: Past) -> None:
    """A file that was never saved has no parent, and its address tells where it was."""
    big = line("file", f"{SITE}pub/big", "present", "max_file_bytes")
    root = f"{SITE}pub/"
    first = past.capture([folder(root), file(f"{root}x")], [big], [listing("file", of=root)])
    second = past.capture([folder(root), file(f"{root}x")], areas=[listing("file", of=root)])
    assert past.changes(first) == {"new": 3} and past.changes(second) == {"gone": 1}
    assert past.events("file", f"{SITE}pub/big") == ["new", "gone"]


def test_fr_ver_05_a_line_names_what_the_object_belongs_to(past: Past) -> None:
    """A cloud gives numbers, and a file that was never saved has no entity with a parent."""
    tree = [folder("1"), folder("2", parent="1")]
    lines = [
        *(line("file", str(n), "present", "max_file_bytes", "2") for n in (5, 6)),
        *(line("folder", "3", "present", "exclude", "1"), line("file", "7", "present", "x")),
    ]
    past.capture(tree, lines, [listing("file", "folder", of="1", without=["3"])])
    second = past.capture([dict(one) for one in tree], [lines[0]], [listing("file", of="1")])
    assert past.changes(second) == {"gone": 1}
    assert past.there(second) == {"1", "2", "3", "5", "7"}  # 7 is nobody's
    third = past.capture([folder("1")], areas=[listing("file", "folder", of="1")])
    assert past.changes(third) == {"gone": 3}
    assert past.there(third) == {"1", "7"}


def test_fr_ver_05_the_root_of_a_listing_is_there(past: Past) -> None:
    """The list was read, so its root exists, whatever the strategy saved of it."""
    root = f"{SITE}pub/"
    past.capture([folder(root), file(f"{root}x", parent=root)], areas=[])
    second = past.capture([page("a")], areas=[listing("file", "folder", of=root)])
    assert past.changes(second) == {"new": 1, "gone": 1} and root in past.there(second)


def test_fr_ver_05_a_listing_without_a_root_is_of_the_address(past: Past) -> None:
    """The pages of a wiki have no common parent."""
    past.capture([page("1"), page("2"), file("f")], areas=[listing("page")])
    other = past.capture([page("9")], areas=[listing("page")], url="https://wiki.example.net/")
    assert past.changes(other) == {"new": 1}
    third = past.capture([page("1")], areas=[listing("page")], url="http://www.example.org")
    assert past.changes(third) == {"gone": 1}
    assert past.there(third) == {"1", "9", "f"}


def test_fr_ver_05_an_attachment_belongs_to_its_page(past: Past) -> None:
    """One that was never saved has no entity with a parent. Its page could not be read."""
    lines = [line("file", name, "present", "max_file_bytes", "1", "page") for name in ("a", "b")]
    past.capture([page("1")], lines, [listing("page"), listing("file")])
    unread = [line("page", "1", "present", "HTTP 500")]
    second = past.capture([], unread, [listing("page"), listing("file", without=["1"])])
    assert past.changes(second) == {}
    third = past.capture([page("1")], lines[:1], [listing("page"), listing("file")])
    assert past.changes(third) == {"gone": 1} and past.there(third) == {"1", "a"}


def test_fr_ver_05_a_list_of_what_the_project_chose(past: Past) -> None:
    """After a change of the project a list does not name what it is not of any more."""
    main, talk = {"space": ["main"]}, {"space": ["talk"]}
    past.capture([page("1"), page("2")], areas=[listing("page", only=main)])
    other = past.capture([page("8"), page("9")], areas=[listing("page", only=talk)])
    assert past.changes(other) == {"new": 2}
    both = {"space": ["talk", "main"]}
    wider = past.capture([page("1"), page("8")], areas=[listing("page", only=both)])
    assert past.changes(wider) == {"gone": 2}  # both lists before were parts of this one
    narrow = past.capture([page("3")], areas=[listing("page", only=main)])
    assert past.changes(narrow) == {"new": 1}  # 1 may be a talk page by now: nobody told
    whole = past.capture([page("3")], areas=[listing("page")])
    assert past.changes(whole) == {"gone": 2} and past.there(whole) == {"3"}
    again = past.capture([], areas=[listing("page", only=main)])
    assert past.changes(again) == {}


def test_fr_ver_05_every_choice_of_the_project_counts(past: Past) -> None:
    chosen = {"api": ["https://example.org/api"], "space": ["main"]}
    past.capture([page("1")], areas=[listing("page", only=chosen)])
    for only in ({**chosen, "api": ["https://example.org/de/api"]}, {**chosen, "type": ["page"]}):
        assert past.changes(past.capture([], areas=[listing("page", only=only)])) == {}
    fewer = past.capture([], areas=[listing("page", only={"api": chosen["api"]})])
    assert past.changes(fewer) == {"gone": 1}


def test_fr_ver_05_a_part_of_a_list_only_says_what_it_is_of(past: Past) -> None:
    main = {"space": ["main"]}
    part = {**listing("page", only=main), "by": "part"}
    past.capture([page("1"), page("2")], areas=[part])
    assert past.changes(past.capture([page("1")], areas=[part])) == {}
    third = past.capture([], areas=[listing("page", only=main)])
    assert past.changes(third) == {"gone": 2}


def test_fr_ver_05_what_no_list_told_is_not_missed_by_a_chosen_one(past: Past) -> None:
    """A capture without an area does not say what it is of, and keeps what is known."""
    main = {"space": ["main"]}
    past.capture([page("1")], areas=[listing("page", only=main), listing("file", only={})])
    past.capture([page("1"), page("2")], areas=[])
    third = past.capture([], areas=[listing("page", only=main)])
    assert past.changes(third) == {"gone": 1} and past.there(third) == {"2"}
    two = [listing("page", only=main), listing("page", only={"space": ["talk"]})]
    past.capture([page("3")], areas=two)  # which of them had it?
    assert past.changes(past.capture([], areas=[listing("page", only=main)])) == {}


def test_fr_ver_05_a_range_is_of_its_numbers_only(past: Past) -> None:
    past.capture([page(f"channel/{n}", kind="message") for n in range(1, 8)], areas=[span(1, 7)])
    names = ["channel/5", "channel/7", "channel/10"]
    second = past.capture([page(n, kind="message") for n in names], areas=[span(5, 10)])
    assert past.changes(second) == {"new": 1, "gone": 1}
    assert past.there(second) == {f"channel/{n}" for n in (1, 2, 3, 4, 5, 7, 10)}


def test_fr_ver_05_comments_below_a_message(past: Past) -> None:
    def comment(number: int) -> dict[str, Any]:
        return page(f"channel/{number}/comment/1", kind="comment", parent=f"channel/{number}")

    messages = [page(f"channel/{n}", kind="message") for n in (1, 2)]
    past.capture([*messages, comment(1), comment(2)], areas=[])
    second = past.capture(
        [dict(one) for one in messages], areas=[listing("comment", of="channel/1"), span(1, 2)]
    )
    assert past.changes(second) == {"gone": 1}
    assert "channel/2/comment/1" in past.there(second)


def test_fr_ver_05_only_the_same_view_counts(past: Past) -> None:
    """Another strategy or login shows less: what it does not show is not deleted."""
    login = ["app_password:editor"]
    everything = [page("open"), page("private")]
    wiki = [listing("page")]
    past.capture(everything, areas=wiki, credentials=login)
    without = past.capture([page("open")], [line("page", "private", "gone", "404")], wiki)
    assert past.changes(without) == {}
    other = past.capture([page("open")], areas=wiki, credentials=["app_password:reader"])
    assert past.changes(other) == {}
    strategy = past.capture([page("open")], areas=wiki, credentials=login, strategy="other")
    assert past.changes(strategy) == {}
    again = past.capture([page("open")], areas=wiki, credentials=login)
    assert past.changes(again) == {"gone": 1}


def test_fr_ver_05_an_answer_to_who_sees_more_counts(past: Past) -> None:
    past.capture([page("a"), page("b")], areas=[])
    second = past.capture([page("a")], [line("page", "b", "gone")], [], credentials=["cookies:me"])
    assert past.changes(second) == {"gone": 1}


def test_fr_ver_05_returned_with_and_without_a_change(past: Past) -> None:
    past.capture([page("a", "one"), page("b", "one")], areas=[])
    past.capture((), [line("page", "a", "gone"), line("page", "b", "gone")], [])
    third = past.capture([page("a", "two")], [line("page", "b", "same")], [])
    assert past.changes(third) == {"returned": 2}
    fourth = past.capture([page("a", "two"), page("b", "two")], areas=[])
    assert past.changes(fourth) == {"changed": 1}
    with past.history() as history:
        found = history.entity("page", "a")
    assert found is not None and found["deleted_detected_at"] is None
    revisions = [one["revision"] for one in found["events"]]
    assert revisions[0] != revisions[2] and revisions[1] is None


def test_fr_ver_05_captures_of_earlier_versions_only_say_what_was_there(past: Past) -> None:
    """ADR-0049, item 12: the first capture that checks finds what they had."""
    past.capture([page("a"), page("b")], maruvan="0.4.1")
    second = past.capture([page("a")], maruvan="0.4.1")
    third = past.capture([page("a")], areas=[listing("page")])
    assert past.changes(second) == {} and past.changes(third) == {"gone": 1}


def test_fr_ver_02_what_an_earlier_version_did_not_name_is_not_new(past: Past) -> None:
    """Maruvan 0.4 skipped large files without a word: they are there, and nobody knows since
    when. A file that the next capture names for the first time is new."""
    big = line("file", "big", "present", "max_file_bytes")
    past.capture([file("a")], maruvan="0.4.1")
    second = past.capture([file("a"), file("b")], [big], [])
    assert past.changes(second) == {"new": 1} and past.there(second) == {"a", "b", "big"}
    third = past.capture([file("a")], [big, line("file", "huge", "present")], [listing("file")])
    assert past.changes(third) == {"new": 1, "gone": 1}
    fourth = past.capture([file("a")], areas=[listing("file")])
    assert past.changes(fourth) == {"gone": 2}
    assert past.events("file", "big") == ["seen", "gone"]


def test_fr_ver_04_an_area_nobody_understands_proves_nothing(past: Past) -> None:
    past.capture([page("a"), page("b")], areas=[])
    newer = {"kinds": ["page"], "by": "sampling", "of": "x"}
    second = past.capture([page("a")], [line("page", "b", "moved")], [newer, listing("page")])
    third = past.capture([page("a")], areas=[newer])
    assert past.changes(second) == {} and past.changes(third) == {}


def test_fr_ver_04_what_was_seen_once_in_a_capture_is_there(past: Past) -> None:
    """The source answered 404 first and then listed the page."""
    past.capture([page("a")], areas=[])
    lines = [line("page", "a", "present"), line("page", "a", "gone")]
    second = past.capture((), lines, [])
    third = past.capture((), lines[::-1], [])
    assert past.changes(second) == {} and past.changes(third) == {}


# --- mass disappearance -----------------------------------------------------------------


def pages(count: int) -> list[dict[str, Any]]:
    return [page(str(number)) for number in range(count)]


def test_fr_ver_07_a_mass_disappearance_waits_for_another_capture(past: Past) -> None:
    past.capture(pages(40), areas=[listing("page")])
    second = past.capture(areas=[listing("page")])
    assert past.changes(second) == {"missing": 40} and past.there(second) == set()
    with past.history() as history:
        found = history.entity("page", "1")
        assert found is not None and found["state"] == "missing"
        assert found["deleted_detected_at"] is None
    third = past.capture(pages(10), areas=[listing("page")])
    assert past.changes(third) == {"gone": 30}  # those that are back were never deleted
    with past.history() as history:
        found = history.entity("page", "20")
        assert found is not None and found["state"] == "gone"
        assert found["deleted_detected_at"] == "2026-01-01T02:00:00Z"  # the second capture
        assert {name for _, name, state in history.at(second) if state == "missing"} == {
            str(number) for number in range(40)
        }
    assert past.events("page", "1") == ["new", "missing", "seen"]


def test_fr_ver_07_a_mass_of_several_kinds(past: Past) -> None:
    both = [listing("page", "file")]
    past.capture([*pages(12), *(file(f"f{number}") for number in range(12))], areas=both)
    second = past.capture((), areas=both)
    assert past.changes(second) == {"missing": 24}


def test_fr_ver_07_a_second_mass_does_not_put_off_the_first(past: Past) -> None:
    past.capture(pages(40), areas=[listing("page")])
    moved = [page(f"new/{number}") for number in range(60)]
    second = past.capture(moved, areas=[listing("page")])
    third = past.capture((), areas=[listing("page")])
    assert past.changes(second) == {"new": 60, "missing": 40}
    assert past.changes(third) == {"gone": 40, "missing": 60}


@pytest.mark.parametrize(("known", "left", "waits"), [(38, 19, False), (39, 19, True)])
def test_fr_ver_07_more_than_half(past: Past, known: int, left: int, waits: bool) -> None:
    past.capture(pages(known), areas=[listing("page")])
    second = past.capture(pages(left), areas=[listing("page")])
    lost = known - left
    assert past.changes(second) == ({"missing": lost} if waits and lost >= 20 else {"gone": lost})


def test_fr_ver_07_an_empty_list_of_one_kind(past: Past) -> None:
    """The API of a site answers with no pages at all, beside a thousand posts."""
    posts = [page(f"p{number}", kind="post") for number in range(200)]
    past.capture([*pages(25), *posts], areas=[listing("page"), listing("post")])
    second = past.capture(
        [dict(one) for one in posts[1:]], areas=[listing("page"), listing("post")]
    )
    assert past.changes(second) == {"missing": 25, "gone": 1}


# --- the file ---------------------------------------------------------------------------


def dump(past: Past, **options: Any) -> list[Any]:
    """The history without the numbers of its rows."""
    with past.history(**options) as history:
        return [
            history.changes(),
            sorted(
                history.db.execute(
                    "SELECT o.kind, o.native_id, o.state, c.capture_id, e.what, e.revision, "
                    "e.entity_id, p.native_id FROM objects o JOIN events e ON e.object = o.id "
                    "JOIN captures c ON c.seq = e.capture LEFT JOIN objects p ON p.id = o.parent"
                ).fetchall(),
                key=repr,
            ),
        ]


def three(past: Past) -> list[str]:
    wiki = [listing("page")]
    return [
        past.capture([page("a", "one"), page("b"), page("c")], areas=wiki),
        past.capture([page("a", "two"), page("c")], areas=wiki),
        past.capture([page("a", "two"), page("b")], areas=wiki),
    ]


def test_a_history_is_the_same_added_to_and_built_again(past: Past) -> None:
    wiki = [listing("page")]
    past.capture([page("a", "one"), page("b"), page("c")], areas=wiki)
    dump(past)
    past.capture([page("a", "two"), page("c")], areas=wiki)
    added = dump(past)
    assert added[1] and added == dump(past, fresh=True)


def test_a_new_capture_is_added_and_nothing_is_built_again(past: Past) -> None:
    three(past)
    history, stats = open_history(past.storage, past.directory)
    history.close()
    assert (stats.added, stats.rebuilt) == (3, False)
    past.capture([page("a")])
    history, stats = open_history(past.storage, past.directory)
    history.close()
    assert (stats.captures, stats.added, stats.rebuilt) == (4, 1, False)
    history, stats = open_history(past.storage, past.directory)
    history.close()
    assert (stats.added, stats.rebuilt) == (0, False)


def test_a_capture_that_is_taken_away_and_comes_back(past: Past, tmp_path: Path) -> None:
    ids = three(past)
    whole = dump(past)
    away = tmp_path / past.folder(ids[1]).name
    shutil.move(past.folder(ids[1]), away)
    assert past.changes(ids[2]) == {"changed": 1, "gone": 1}  # against the first one
    assert past.events("page", "b") == ["new"]
    shutil.move(away, past.captures / away.name)
    assert dump(past) == whole


def test_an_older_capture_that_is_imported_takes_its_place(past: Past) -> None:
    second = past.capture([page("a", "two"), page("b")], areas=[listing("page")], hour=5)
    assert past.changes(second) == {"new": 2}
    past.capture([page("a", "one")], hour=2)
    assert past.changes(second) == {"new": 1, "changed": 1}


def test_a_damaged_capture_is_left_out(past: Past) -> None:
    ids = three(past)
    entities = past.folder(ids[1]) / "data/normalized/entities.jsonl.gz"
    entities.write_bytes(entities.read_bytes()[:-20])
    with past.history() as history:
        assert history.changes()[ids[1]] is None
    history, stats = open_history(past.storage, past.directory)
    history.close()
    assert [Path(one["capture"]).name for one in stats.errors] == [past.folder(ids[1]).name]
    assert past.changes(ids[2]) == {"changed": 1, "gone": 1}
    entities.unlink()  # the manifest names it: not a capture without entities
    with past.history(fresh=True) as history:
        assert history.changes()[ids[1]] is None


def test_a_damaged_history_is_built_again(past: Past) -> None:
    three(past)
    whole = dump(past)
    path = history_paths(past.storage, past.project_id)[0]
    assert path.is_file()
    path.write_bytes(b"not a database" * 100)
    assert dump(past) == whole
    with database(path) as db:  # of an older format
        db.execute("PRAGMA user_version = 99")
    db.close()
    assert dump(past) == whole


@pytest.mark.skipif(sys.platform == "win32", reason="folders have no write permission there")
def test_a_storage_that_cannot_be_written_has_its_history_in_the_cache(past: Past) -> None:
    ids = three(past)
    own, cached = history_paths(past.storage, past.project_id)
    whole = dump(past)
    past.storage.chmod(0o500)
    own.parent.chmod(0o500)
    own.chmod(0o400)
    try:
        if open_for_writing(own):
            pytest.skip("this user may write everything")
        assert dump(past) == whole and cached.is_file()
        past.capture([page("a", "three")])
        assert dump(past)[1] != whole[1]
    finally:
        past.storage.chmod(0o700)
        own.parent.chmod(0o700)
        own.chmod(0o600)
    assert past.changes(ids[0]) == {"new": 3} and not cached.exists()


def open_for_writing(path: Path) -> bool:
    try:
        path.open("ab").close()
    except OSError:
        return False
    return True


def test_fr_sto_14_nothing_is_made_in_the_place_of_a_storage(past: Past, tmp_path: Path) -> None:
    three(past)
    gone = tmp_path / "gone"
    with pytest.raises(HistoryUnavailable):
        open_history(gone, past.directory)
    assert not gone.exists()


def test_a_project_without_an_id_has_no_history(past: Past) -> None:
    (past.directory / "project.yaml").write_text("name: x\n", encoding="utf-8")
    with pytest.raises(UsageError, match="no project id"):
        past.history()


def test_the_history_of_a_project_that_left_is_deleted(past: Past) -> None:
    three(past)
    path = history_paths(past.storage, past.project_id)[0]
    past.history().close()
    forget_others(past.storage, [past.project_id])
    assert path.is_file()
    forget_history(past.storage, past.project_id)
    assert not path.exists()
    past.history().close()
    forget_others(past.storage, [])
    assert not path.exists()


def test_a_page_of_changes(past: Past) -> None:
    first = past.capture(pages(7))
    with past.history() as history:
        page_one = history.changed(first, limit=5)
        page_two = history.changed(first, after=page_one[-1]["number"], limit=5)
        with pytest.raises(UsageError, match="no capture"):
            history.changed("cap_unknown")
        assert history.entity("page", "unknown") is None
    assert [one["native_id"] for one in page_one + page_two] == [str(n) for n in range(7)]
    assert {one["event"] for one in page_one} == {"new"} and page_one[0]["entity_id"]


def test_a_parent_above_itself_does_not_hang(past: Past) -> None:
    ring = [folder("a", parent="b"), folder("b", parent="a"), file("f", parent="a")]
    past.capture(ring, areas=[])
    second = past.capture([page("x")], areas=[listing("file", of="top")])
    assert past.changes(second) == {"new": 1}


# --- a model of a source ----------------------------------------------------------------


@pytest.mark.parametrize("seed", range(12))
def test_fr_ver_05_no_false_deletion_in_a_random_history(past: Past, seed: int) -> None:
    """A source changes at random and is captured at random: by a list with branches that
    cannot be read, a range, single questions some of which are refused, or a crawl that
    stops. What is found gone is gone, and after a full check everything is as it is there."""
    chance = random.Random(seed)
    source: dict[int, int] = {}
    deleted: dict[int, int] = {}
    known: set[int] = set()
    saved: set[int] = set()
    last = 0
    folders = [folder(f"top/{n}", parent="top") for n in range(4)]

    def name(number: int) -> str:
        return f"channel/{number}"

    for _ in range(10):
        for _ in range(chance.randrange(12)):
            last += 1
            source[last] = 0
        for number in list(source):
            what = chance.random()
            if what < 0.06:
                deleted[number] = source.pop(number)
            elif what < 0.15:
                source[number] += 1
        for number in [one for one in deleted if chance.random() < 0.05]:
            source[number] = deleted.pop(number)
        entities = [folder("top"), *(dict(one) for one in folders)]
        lines: list[dict[str, Any]] = []

        def take(number: int, into: Any = entities, named: Any = lines) -> None:
            known.add(number)
            if chance.random() < 0.1:
                named.append(line("message", name(number), "present", "limit"))
            else:
                saved.add(number)
                text, above = f"version {source[number]}", f"top/{number % 4}"
                into.append(page(name(number), text, kind="message", parent=above))

        how = chance.choice(["listing", "range", "asked", "stopped"])
        full, areas = False, []
        if how == "listing":
            unread = {n for n in range(4) if chance.random() < 0.15}
            for number in [n for n in source if n % 4 not in unread]:
                take(number)
            areas = [listing("message", of="top", without=[f"top/{n}" for n in sorted(unread)])]
            full = not unread
        elif how == "range" and last:
            start = chance.randrange(1, last + 1)
            for number in [n for n in source if n >= start]:
                take(number)
            areas, full = [span(start, last)], start == 1
        elif how == "asked":
            for number in sorted(known | set(source)):
                if chance.random() < 0.1:
                    continue  # refused, or no answer
                if number in source:
                    take(number)
                elif number in known:
                    lines.append(line("message", name(number), "gone", "404"))
        else:
            for number in [n for n in source if chance.random() < 0.5]:
                take(number)
        capture = past.capture(entities, lines, areas)
        with past.history() as history:
            states = {
                native_id: state
                for kind, native_id, state in history.at(capture)
                if kind == "message"
            }
            found = {
                one["native_id"]
                for one in history.changed(capture, limit=1000)
                if one["event"] in ("gone", "missing")
            }
        assert not found & {name(number) for number in source}, (seed, how)
        there = {native_id for native_id, state in states.items() if state == "there"}
        now = {name(number) for number in source}
        if full:
            # a list does not tell of a message that was never saved: nobody knows its folder
            unsaved = {name(number) for number in known - saved} if how == "listing" else set()
            assert there - unsaved == now - unsaved, (seed, how)
    whole = dump(past)
    assert whole == dump(past, fresh=True)


# --- incremental captures (FR-VER-02, FR-VER-08) -----------------------------------------


def same(native_id: str, capture: str, kind: str = "page") -> dict[str, Any]:
    return line(kind, native_id, "same", capture=capture)


def test_fr_ver_02_an_object_that_returned_as_it_was(past: Past) -> None:
    """The page was gone, and now the site has the version that the first capture saved: the event
    has it, as when it had been saved again."""
    every = [listing("page")]
    first = past.capture([page("a", "one"), page("b")], areas=every)
    past.capture([], [same("b", first)], every)
    third = past.capture([], [same("a", first), same("b", first)], every)
    assert past.changes(third) == {"returned": 1}
    with past.history() as history:
        found = history.entity("page", "a")
    assert found is not None and found["state"] == "there"
    new, gone, returned = found["events"]
    assert (gone["event"], gone["entity_id"]) == ("gone", None)
    for name in ("entity_id", "revision", "held_by"):
        assert returned[name] == new[name] is not None
    fourth = past.capture([], [same("a", first), same("b", first)], every)
    assert past.changes(fourth) == {}


def test_fr_ver_08_what_did_not_change_is_there_and_has_no_event(past: Past) -> None:
    every = [listing("page")]
    first = past.capture([page("a", "one"), page("b", "one"), page("c")], areas=every)
    second = past.capture([page("b", "two")], [same("a", first), same("c", first)], every)
    third = past.capture([], [same("a", first), same("b", second)], every)
    assert past.changes(second) == {"changed": 1}
    assert past.changes(third) == {"gone": 1}
    assert past.there(third) == {"a", "b"}
    assert past.events("page", "a") == ["new"]
    assert past.events("page", "b") == ["new", "changed"]
    with past.history() as history:
        assert not history.changed(third, limit=10)[1:]
        found = history.entity("page", "a")
        assert found is not None and found["events"][0]["entity_id"]


def test_fr_ver_08_a_capture_that_is_not_here_is_named(past: Past) -> None:
    every = [listing("page")]
    first = past.capture([page("a", "one"), page("b", "one")], areas=every)
    second = past.capture([page("b", "two")], [same("a", first)], every)
    third = past.capture([], [same("a", first), same("b", second)], every)
    whole = dump(past)
    kept = past.folder(first)
    away = kept.rename(past.storage / kept.name)
    assert past.there(third) == past.there(second) == {"a", "b"}
    assert past.changes(third) == {}
    with past.history() as history:
        found = history.entity("page", "a")
    assert found is not None
    [event] = found["events"]
    assert (event["entity_id"], event["held_by"], event["away"]) == (None, None, first)
    away.rename(kept)
    assert dump(past) == whole


def test_a_line_may_name_another_version_than_the_last_one(past: Past) -> None:
    """A capture between the two was imported later: the object went back to what it was."""
    every = [listing("page")]
    first = past.capture([page("a", "one")], areas=every, hour=1)
    third = past.capture([], [same("a", first)], every, hour=3)
    assert past.events("page", "a") == ["new"]
    second = past.capture([page("a", "two")], areas=every, hour=2)
    assert past.events("page", "a") == ["new", "changed", "changed"]
    assert past.changes(second) == past.changes(third) == {"changed": 1}
    with past.history() as history:
        found = history.entity("page", "a")
    assert found is not None
    assert found["events"][-1]["held_by"] == past.folder(first).name


def test_a_line_that_names_nothing_true_proves_only_that_it_was_there(past: Past) -> None:
    every = [listing("page")]
    first = past.capture([page("a", "one")], areas=every)
    second = past.capture([], [same("a", first), same("never", first)], every)
    assert past.there(second) == {"a", "never"}
    with past.history() as history:
        found = history.entity("page", "never")
    assert found is not None and found["events"][0]["entity_id"] is None
