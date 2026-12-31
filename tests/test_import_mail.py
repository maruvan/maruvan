"""Strategy ``import.mail``: mbox, EML, EMLX, Maildir and PST (catalog 1.15)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import mailbox
import os
import sys
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator

import maruvan_schemas
from mail_fixture import (
    PDF,
    PNG,
    broken,
    first,
    install_readpst,
    mbox_bytes,
    messages,
    path_without_readpst,
    second,
    stored,
    third,
    write_emls,
    write_emlx,
    write_maildir,
    write_mbox,
    write_pst,
    write_thunderbird,
)
from maruvan_core.events import Emitter
from maruvan_core.export import iter_entities
from maruvan_core.normalize import normalize_capture
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import RunOutput
from maruvan_core.registry import discover_normalizers
from maruvan_core.runner import RunRequest, RunResult, _write_entities, run_project
from maruvan_core.storage import Storage
from maruvan_strategies.mail import storage as mail_storage
from maruvan_strategies.mail.message import iso_date, message_ids, parse_message
from maruvan_strategies.mail.sources import (
    MboxReader,
    folder_name,
    mailbox_name,
    maildir_flags,
    scan,
    sniff,
)

needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="the fake readpst is a script")


def write_project(directory: Path, path: str, options: str = "", *, name: str = "mail") -> Path:
    project = directory / f"{name}.yaml"
    project.write_text(
        f'maruvan: "1.1"\nkind: project\nname: {name}\ntitle: My mail\n'
        "description: Old mailboxes.\n"
        f"target:\n  path: {path}\n"
        "strategy:\n  id: import.mail\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return project


def run(path: Path, storage: Path, **kwargs: Any) -> RunResult:
    return run_project(RunRequest(path=path, storage_root=storage, events=Emitter(), **kwargs))


def mail_files(capture: Path) -> dict[str, bytes]:
    root = capture / "data" / "mail"
    if not root.exists():
        return {}
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def entities(capture: Path) -> list[dict[str, Any]]:
    path = capture / "data" / "normalized" / "entities.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        found = [json.loads(line) for line in fh]
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in found:
        validator.validate(entity)
    return found


def messages_of(capture: Path) -> dict[str, dict[str, Any]]:
    return {e["title"]: e for e in entities(capture) if e["kind"] == "message"}


def folders_of(found: list[dict[str, Any]]) -> set[str]:
    return {e["extra"]["path"] for e in found if e["kind"] == "folder"}


# --- sources and parsing ---------------------------------------------------------------


@pytest.mark.parametrize("crlf", [False, True])
def test_mbox_reader_splits_messages(crlf: bool) -> None:
    data = mbox_bytes([first(), second(), third()], crlf=crlf)
    reader = MboxReader(io.BytesIO(data))
    found = []
    offsets = []
    while reader.next_offset is not None:
        offsets.append(reader.next_offset)
        out = bytearray()
        entry = reader.read(out.extend)
        assert entry is not None and entry[1].startswith(b"From sender@example.org")
        found.append(bytes(out))
    expected = [stored(m) for m in (first(), second(), third())]
    if crlf:
        expected = [m.replace(b"\n", b"\r\n") for m in expected]
    assert found == expected  # the separating empty line is dropped, >From kept
    assert b">From the start of a line" in found[0]
    # resuming at an offset reads from that message on
    resumed = MboxReader(io.BytesIO(data), offsets[2])
    out = bytearray()
    resumed.read(out.extend)
    assert bytes(out) == expected[2] and resumed.next_offset is None


def test_mbox_reader_matches_the_standard_library(tmp_path: Path) -> None:
    path = tmp_path / "std.mbox"
    box = mailbox.mbox(str(path))
    for n in range(200):
        msg = EmailMessage()
        msg["From"] = f"user{n}@example.org"
        msg["Message-ID"] = f"<{n}@example.org>"
        lines = ["From here", "", ">From quoted", "text"][: n % 5] or ["only line"]
        msg.set_content("\n".join(lines) + "\n", cte="8bit")
        box.add(msg)
    box.flush()
    box.close()
    std = mailbox.mbox(str(path))
    expected = [std.get_bytes(key) for key in std.iterkeys()]
    std.close()
    expected = [m.replace(b"\n", os.linesep.encode()) for m in expected]  # as it is in the file
    found = []
    with path.open("rb") as fh:
        reader = MboxReader(fh)
        while reader.next_offset is not None:
            out = bytearray()
            reader.read(out.extend)
            found.append(bytes(out))
    assert found == expected


def test_names_and_sniffing(tmp_path: Path) -> None:
    assert folder_name("Inbox.sbd/Work") == "Inbox/Work"
    assert folder_name(".Archive.2024") == "Archive/2024"
    assert folder_name("INBOX.mbox/Messages") == "INBOX/Messages"
    assert mailbox_name("2024-May.txt.gz") == "2024-May"
    assert mailbox_name("Вся почта.mbox") == "Вся почта"
    assert mailbox_name("Inbox") == "Inbox"
    assert mailbox_name("archive.pst") == "archive"
    assert maildir_flags("1714557600.M1P1.host:2,SR") == ("replied", "seen")
    assert maildir_flags("1714557600.M1P1.host!2,F") == ("flagged",)
    assert maildir_flags("1714557600.M1P1.host") == ()
    write_mbox(tmp_path / "a", [first()])
    write_mbox(tmp_path / "b.gz", [first()], gz=True)
    (tmp_path / "c.eml").write_bytes(first())
    write_pst(tmp_path / "d.pst")
    (tmp_path / "e.txt").write_bytes(b"Hello: not really\nmail\n")
    assert sniff(tmp_path / "a") == ("mbox", False)
    assert sniff(tmp_path / "b.gz") == ("mbox", True)
    assert sniff(tmp_path / "c.eml") == ("eml", False)
    assert sniff(tmp_path / "d.pst") == ("pst", False)
    assert sniff(tmp_path / "e.txt") == (None, False)


def test_parse_message() -> None:
    parsed = parse_message(first())
    assert parsed.subject == "Отчёт за май"
    assert parsed.date == "2024-05-01T10:00:00Z"
    assert parsed.message_id == "m1@example.org"
    assert parsed.author == {"native_id": "ivan@example.org", "name": "Иван Петров"}
    assert parsed.addresses["to"] == [
        {"name": "Анна", "address": "anna@example.org"},
        {"name": None, "address": "bob@example.org"},
    ]
    assert parsed.labels == ["Входящие", "Важное"]
    assert parsed.text is not None and parsed.text.startswith("Привет!")

    reply = parse_message(second())
    assert reply.in_reply_to == "m1@example.org" and reply.references == ["m1@example.org"]
    assert [(a.name, a.mime, a.data) for a in reply.attachments] == [
        ("Отчёт.pdf", "application/pdf", PDF),
        ("logo.png", "image/png", PNG),
    ]
    assert reply.html is not None and "<script>" not in reply.html and "<b>" in reply.html

    html_only = parse_message(third())
    assert html_only.text == "Спасибо Получил."
    assert html_only.date is None  # "not a date"

    damaged = parse_message(broken())
    assert damaged.message_id is None and damaged.date is None
    assert damaged.text is not None and "unknown charset" in damaged.text

    headers = parse_message(second(), headers_only=True)
    assert headers.subject == "Re: Отчёт за май" and headers.attachments == []
    assert iso_date("Wed May 01 10:00:00 2024") == "2024-05-01T10:00:00Z"
    assert message_ids("<a@b> <c@d> <a@b>") == ["a@b", "c@d"]


def test_scan_skips_links_and_other_files(tmp_path: Path) -> None:
    root = write_thunderbird(tmp_path / "Local Folders")
    if sys.platform != "win32":
        (root / "link").symlink_to(root / "Inbox")
    found = scan(root)
    assert [(s.rel, s.folder) for s in found.sources] == [
        ("Inbox", "Inbox"),
        ("Trash", "Trash"),
        ("Inbox.sbd/Work", "Inbox/Work"),
    ]
    reasons = dict(found.skipped)
    assert reasons["Inbox.msf"] == "not_mail"
    if sys.platform != "win32":
        assert reasons["link"] == "link"


def test_entities_may_be_a_generator(tmp_path: Path) -> None:
    package = PackageWriter(tmp_path / "capture")
    _write_entities(package, RunOutput(entities=iter([])))
    assert not (package.data / "normalized").exists()
    _write_entities(package, RunOutput(entities=({"n": n} for n in range(3))))
    with gzip.open(package.data / "normalized" / "entities.jsonl.gz", "rt") as fh:
        assert [json.loads(line) for line in fh] == [{"n": 0}, {"n": 1}, {"n": 2}]


# --- imports ---------------------------------------------------------------------------


def test_import_mbox(tmp_path: Path) -> None:
    mbox = write_mbox(tmp_path / "exports" / "Вся почта.mbox", messages())
    result = run(write_project(tmp_path, "exports/Вся почта.mbox"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and result.manifest
    bagit.Bag(str(capture)).validate()
    manifest = result.manifest
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["project"]["input_path"] == "exports/Вся почта.mbox"
    assert manifest["stats"]["requests"] == 0
    coverage = manifest["coverage"]
    assert coverage["complete"] is True
    assert coverage["messages"] == 4 and coverage["folders"] == {"Вся почта": 4}
    [source] = coverage["source"]["files"]
    sha = hashlib.sha256(mbox.read_bytes()).hexdigest()
    assert source == {
        "path": "Вся почта.mbox",
        "kind": "mbox",
        "bytes": mbox.stat().st_size,
        "sha256": sha,
        "messages": 4,
        "copy": "data/source/Вся почта.mbox",
    }
    assert (capture / "data" / "source" / "Вся почта.mbox").read_bytes() == mbox.read_bytes()
    roles = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert roles["data/source/Вся почта.mbox"] == "raw"
    assert roles["data/mail/Вся почта/000001.eml"] == "file"

    saved = mail_files(capture)
    assert set(saved) == {f"Вся почта/00000{n}.eml" for n in range(1, 5)}
    assert saved["Вся почта/000001.eml"] == stored(first())
    assert saved["Вся почта/000002.eml"] == second()

    found = messages_of(capture)
    report, reply, thanks, damaged = (
        found["Отчёт за май"],
        found["Re: Отчёт за май"],
        found["Re: Re: Отчёт за май"],
        found["Broken"],
    )
    assert report["native_id"] == "m1@example.org"
    assert report["author"] == {"native_id": "ivan@example.org", "name": "Иван Петров"}
    assert report["created_at"] == "2024-05-01T10:00:00Z"
    assert report["extra"]["labels"] == ["Входящие", "Важное"]
    assert report["extra"]["source"] == "Вся почта.mbox#1"
    assert report["extra"]["mbox_from"].startswith("From sender@example.org")
    assert report["file"] == {
        "path": "data/mail/Вся почта/000001.eml",
        "size": len(stored(first())),
        "mime": "message/rfc822",
        "sha256": hashlib.sha256(stored(first())).hexdigest(),
    }
    assert report["thread_id"] is None and report["reply_to_id"] is None
    assert reply["reply_to_id"] == report["id"] and reply["thread_id"] == report["id"]
    assert thanks["reply_to_id"] == reply["id"] and thanks["thread_id"] == report["id"]
    assert reply["extra"]["attachments"] == [
        {
            "name": "Отчёт.pdf",
            "mime": "application/pdf",
            "size": len(PDF),
            "sha256": hashlib.sha256(PDF).hexdigest(),
        },
        {
            "name": "logo.png",
            "mime": "image/png",
            "size": len(PNG),
            "sha256": hashlib.sha256(PNG).hexdigest(),
        },
    ]
    assert reply["attachments"] == []  # not extracted by default
    assert reply["content_html"] and "<script>" not in reply["content_html"]
    assert thanks["created_at"] == "2024-05-01T10:00:00Z"  # from the From_ line
    assert damaged["native_id"].startswith("sha256:")
    [folder] = [e for e in entities(capture) if e["kind"] == "folder" and e["title"] == "Вся почта"]
    assert report["parent_id"] == folder["id"]
    assert coverage["attachments"] == 2


@pytest.mark.parametrize("layout", ["maildir", "thunderbird", "emls", "emlx", "gzip"])
def test_other_layouts(tmp_path: Path, layout: str) -> None:
    source = tmp_path / "source"
    expected: dict[str, int]
    if layout == "maildir":
        if sys.platform == "win32":
            pytest.skip("Windows has no file names with a colon")
        write_maildir(source)
        expected = {"": 2, "Sent": 1, "Archive/2024": 1}
    elif layout == "thunderbird":
        write_thunderbird(source)
        expected = {"Inbox": 2, "Inbox/Work": 1, "Trash": 1}
    elif layout == "emls":
        write_emls(source)
        expected = {"2024": 2, "2025": 1}
    elif layout == "emlx":
        write_emlx(source)
        expected = {"INBOX/Messages": 2}
    else:
        write_mbox(source / "2024-May.txt.gz", [first(), second()], gz=True)
        expected = {"2024-May": 2}
    result = run(write_project(tmp_path, "source"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    bagit.Bag(str(result.capture_dir)).validate()
    assert result.manifest["coverage"]["folders"] == expected
    found = messages_of(result.capture_dir)
    assert found["Отчёт за май"]["file"]["size"] > 0
    if layout == "maildir":
        inbox = [e for e in entities(result.capture_dir) if e["extra"].get("folder") == ""]
        assert inbox[0]["extra"]["flags"] == ["replied", "seen"]
        archived = [e for e in entities(result.capture_dir) if e["extra"].get("duplicate_of")]
        assert len(archived) == 1  # the same message in Archive/2024
        assert result.manifest["coverage"]["duplicates"] == 1
    if layout == "emlx":
        saved = mail_files(result.capture_dir)
        assert saved["INBOX/Messages/000001.eml"] == first()  # without the length and plist
    if layout == "gzip":
        [source_file] = result.manifest["coverage"]["source"]["files"]
        assert source_file["compressed"] is True
    if layout in ("thunderbird", "emls"):
        skipped = (result.capture_dir / "data" / "logs" / "skipped.tsv").read_text("utf-8")
        assert "not_mail" in skipped


def test_folders_and_exclude(tmp_path: Path) -> None:
    write_thunderbird(tmp_path / "tb")
    result = run(
        write_project(tmp_path, "tb", "    folders: [Inbox]\n    exclude: ['Trash*']\n"),
        tmp_path / "storage",
    )
    assert result.exit_code == 0, result.message
    assert result.manifest
    assert result.manifest["coverage"]["folders"] == {"Inbox": 2, "Inbox/Work": 1}
    reasons = {s["reason"] for s in result.manifest["coverage"]["skipped"]}
    assert "exclude" in reasons


def test_extract_attachments(tmp_path: Path) -> None:
    write_mbox(tmp_path / "box.mbox", [first(), second()])
    result = run(
        write_project(tmp_path, "box.mbox", "    extract_attachments: true\n"),
        tmp_path / "storage",
    )
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    saved = mail_files(result.capture_dir)
    assert saved["box/000002/Отчёт.pdf"] == PDF
    assert saved["box/000002/logo.png"] == PNG
    found = entities(result.capture_dir)
    reply = next(e for e in found if e["title"] == "Re: Отчёт за май")
    files = {e["id"]: e for e in found if e["kind"] == "file"}
    assert [files[a["entity_id"]]["title"] for a in reply["attachments"]] == [
        "Отчёт.pdf",
        "logo.png",
    ]
    pdf = next(f for f in files.values() if f["title"] == "Отчёт.pdf")
    assert pdf["parent_id"] == reply["id"]
    assert pdf["file"]["path"] == "data/mail/box/000002/Отчёт.pdf"


def test_keep_source_false(tmp_path: Path) -> None:
    mbox = write_mbox(tmp_path / "box.mbox", [first()])
    result = run(write_project(tmp_path, "box.mbox", "    keep_source: false\n"), tmp_path / "s")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    assert not (result.capture_dir / "data" / "source").exists()
    [source] = result.manifest["coverage"]["source"]["files"]
    assert source["sha256"] == hashlib.sha256(mbox.read_bytes()).hexdigest()
    assert "copy" not in source


@needs_posix
def test_pst_through_readpst(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = install_readpst(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{bin_dir}:{path_without_readpst()}")
    pst = write_pst(tmp_path / "archive.pst")
    result = run(write_project(tmp_path, "archive.pst"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    bagit.Bag(str(result.capture_dir)).validate()
    manifest = result.manifest
    assert {"name": "readpst", "version": "0.6.76"} in manifest["software"]
    assert manifest["coverage"]["folders"] == {
        "archive/Personal Folders/Inbox": 2,
        "archive/Personal Folders/Sent Items": 1,
    }
    [source] = manifest["coverage"]["source"]["files"]
    assert source["kind"] == "pst" and source["copy"] == "data/source/archive.pst"
    assert (result.capture_dir / "data" / "source" / "archive.pst").read_bytes() == pst.read_bytes()
    found = messages_of(result.capture_dir)
    assert found["Re: Отчёт за май"]["reply_to_id"] == found["Отчёт за май"]["id"]
    assert found["Отчёт за май"]["extra"]["source"] == ("archive.pst!Personal Folders/Inbox/1.eml")
    log = (result.capture_dir / "data" / "logs" / "readpst.log").read_text("utf-8")
    assert "exit code 0" in log
    assert not (result.capture_dir / ".tmp").exists()


@needs_posix
def test_readpst_failure_is_partial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = install_readpst(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{bin_dir}:{path_without_readpst()}")
    monkeypatch.setenv("FAKE_READPST_EXIT", "1")
    write_pst(tmp_path / "archive.pst")
    result = run(write_project(tmp_path, "archive.pst"), tmp_path / "storage")
    assert result.exit_code == 3, result.message  # what readpst wrote is kept
    assert result.manifest
    assert result.manifest["coverage"]["messages"] == 3
    assert result.manifest["coverage"]["complete"] is False


def test_pst_without_readpst(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", path_without_readpst())
    write_pst(tmp_path / "only" / "archive.pst")
    result = run(write_project(tmp_path, "only/archive.pst"), tmp_path / "storage")
    assert result.exit_code == 4  # a person installs the tool (FR-TOOL-03, FR-TOOL-07)
    assert result.message and "readpst" in result.message

    # beside other mail the PST is skipped and the capture is partial
    write_mbox(tmp_path / "only" / "box.mbox", [first()])
    result = run(write_project(tmp_path, "only", name="mixed"), tmp_path / "storage")
    assert result.exit_code == 3, result.message
    assert result.manifest
    reasons = {s["reason"] for s in result.manifest["coverage"]["skipped"]}
    assert "readpst_missing" in reasons
    assert result.manifest["coverage"]["messages"] == 1


def test_not_mail(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("just text\n", encoding="utf-8")
    result = run(write_project(tmp_path, "notes.txt"), tmp_path / "storage")
    assert result.exit_code == 2
    assert result.message and "not an mbox" in result.message
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "a.txt").write_text("text\n", encoding="utf-8")
    result = run(write_project(tmp_path, "empty", name="empty"), tmp_path / "storage")
    assert result.exit_code == 2
    assert result.message and "no mail found" in result.message


def test_large_message_is_indexed_by_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mail_storage, "MAX_PARSE_BYTES", 100)
    write_mbox(tmp_path / "box.mbox", [second()])
    result = run(write_project(tmp_path, "box.mbox"), tmp_path / "storage")
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    [reply] = messages_of(result.capture_dir).values()
    assert reply["extra"]["headers_only"] is True
    assert reply["text"] is None and "attachments" not in reply["extra"]
    assert mail_files(result.capture_dir)["box/000001.eml"] == second()


def test_interrupted_import_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_mbox(tmp_path / "box.mbox", messages())
    project = write_project(tmp_path, "box.mbox")
    storage = tmp_path / "storage"
    original = mail_storage.MailImport._finish
    calls = {"n": 0}

    def failing_finish(self: Any, key: str, local: str, *args: Any, **kwargs: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            self.package.path(local).write_bytes(b"half of a message")
            raise RuntimeError("power cut")
        original(self, key, local, *args, **kwargs)

    monkeypatch.setattr(mail_storage.MailImport, "_finish", failing_finish)
    with pytest.raises(RuntimeError, match="power cut"):
        run(project, storage)
    monkeypatch.undo()
    captures = Storage(storage).project_dir("default", "mail") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    result = run(project, storage)
    assert result.exit_code == 0, result.message
    assert result.capture_dir and result.manifest
    bagit.Bag(str(result.capture_dir)).validate()
    saved = mail_files(result.capture_dir)
    assert set(saved) == {f"box/00000{n}.eml" for n in range(1, 5)}  # no -1 copies, no gaps
    assert saved["box/000003.eml"] == third()
    assert result.manifest["coverage"]["messages"] == 4
    assert len(messages_of(result.capture_dir)) == 4


def test_dry_run(tmp_path: Path) -> None:
    write_emls(tmp_path / "emls")
    result = run(write_project(tmp_path, "emls"), tmp_path / "storage", dry_run=True)
    assert result.exit_code == 0
    assert result.plan is not None
    assert result.plan["sources"] == {"eml": 3}
    assert result.plan["estimate"]["messages"] == 3
    assert any("персональные данные" in w for w in result.plan["warnings"])
    assert not (tmp_path / "storage").exists()


def test_fr_cli_04_dry_run_estimate_applies_folders_and_exclude(tmp_path: Path) -> None:
    """The estimate counts only what the run imports: ``folders`` and ``exclude`` apply."""
    tb = write_thunderbird(tmp_path / "tb")
    inbox = (tb / "Inbox").stat().st_size + (tb / "Inbox.sbd" / "Work").stat().st_size
    storage = tmp_path / "storage"

    result = run(write_project(tmp_path, "tb", "    folders: [Inbox]\n"), storage, dry_run=True)
    assert result.exit_code == 0, result.message
    assert result.plan is not None
    assert result.plan["sources"] == {"mbox": 2}
    assert result.plan["estimate"]["bytes"] == inbox
    assert result.plan["skipped"] == 3  # Trash and the two .msf indexes

    project = write_project(
        tmp_path, "tb", "    exclude: ['Inbox.sbd/*']\n    folders: ['Inbox/*']\n", name="work"
    )
    result = run(project, storage, dry_run=True)
    assert result.plan is not None
    assert result.plan["sources"] == {}
    assert result.plan["estimate"]["bytes"] == 0

    write_emls(tmp_path / "emls")
    project = write_project(tmp_path, "emls", "    folders: ['2024']\n", name="emls")
    result = run(project, storage, dry_run=True)
    assert result.plan is not None
    assert result.plan["sources"] == {"eml": 2}
    assert result.plan["estimate"]["messages"] == 2
    assert not storage.exists()

    # the run imports the same folders that the estimate counted
    result = run(write_project(tmp_path, "tb", "    folders: [Inbox]\n"), storage)
    assert result.exit_code == 0, result.message
    assert result.manifest
    assert result.manifest["coverage"]["folders"] == {"Inbox": 2, "Inbox/Work": 1}


def test_not_enough_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_mbox(tmp_path / "box.mbox", messages())

    class Usage:
        free = 1000

    monkeypatch.setattr(mail_storage.shutil, "disk_usage", lambda _: Usage())
    result = run(write_project(tmp_path, "box.mbox"), tmp_path / "storage")
    assert result.exit_code == 2
    assert result.message and "FR-JOB-09" in result.message


# --- entities from the raw layer --------------------------------------------------------


def rows(capture: Path, name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capture / "data" / name).read_text("utf-8").splitlines()]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no file names with a colon")
def test_fr_ent_07_the_places_of_messages_are_in_the_raw_layer(tmp_path: Path) -> None:
    write_maildir(tmp_path / "source")
    result = run(write_project(tmp_path, "source"), tmp_path / "storage")
    assert result.capture_dir and result.manifest, result.message
    folders = rows(result.capture_dir, mail_storage.FOLDERS)
    assert folders[0] == {"path": "", "title": "source", "directory": "data/mail"}
    assert {"path": "Archive/2024", "title": "2024", "directory": "data/mail/Archive/2024"} in (
        folders
    )
    found = rows(result.capture_dir, mail_storage.MESSAGES)
    assert len(found) == 4
    answered = next(row for row in found if row["folder"] == "" and row["flags"])
    assert answered["source"] == "cur/1714557600.M1P1.host:2,RS"
    assert answered["flags"] == ["replied", "seen"] and answered["mbox_from"] is None
    schemas = {a["path"]: a.get("schema") for a in result.manifest["artifacts"]}
    assert schemas[f"data/{mail_storage.MESSAGES}"] == "urn:maruvan:format:mail-messages:1.0"


def test_fr_ent_07_copies_of_a_message_with_attachments(tmp_path: Path) -> None:
    # copies share their native_id, and so do their attachments
    write_mbox(tmp_path / "box.mbox", [second(), first(), second()])
    result = run(
        write_project(tmp_path, "box.mbox", "    extract_attachments: true\n"),
        tmp_path / "storage",
    )
    assert result.capture_dir, result.message
    found = entities(result.capture_dir)
    assert len({e["id"] for e in found}) == len(found) == 9
    check = normalize_capture(result.capture_dir, discover_normalizers())
    assert (check.status, check.entities) == ("same", 9)


@pytest.mark.parametrize("older", [False, True])
def test_fr_ent_07_a_better_parser_reaches_imported_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older: bool
) -> None:
    monkeypatch.setattr(mail_storage, "MAX_PARSE_BYTES", 100)  # headers only
    write_mbox(tmp_path / "box.mbox", [first(), second()])
    result = run(write_project(tmp_path, "box.mbox"), tmp_path / "storage")
    monkeypatch.undo()
    assert result.capture_dir, result.message
    if older:  # a capture of Maruvan 0.1 has no raw/mail/
        for name in (mail_storage.FOLDERS, mail_storage.MESSAGES):
            (result.capture_dir / "data" / name).chmod(0o644)  # Windows keeps a read-only file
            (result.capture_dir / "data" / name).unlink()
    before = messages_of(result.capture_dir)
    check = normalize_capture(result.capture_dir, discover_normalizers())
    assert (check.status, check.changed, check.added, check.removed) == ("rebuilt", 2, 0, 0)
    after = {e["title"]: e for e in iter_entities(result.capture_dir) if e["kind"] == "message"}
    assert {t: e["id"] for t, e in after.items()} == {t: e["id"] for t, e in before.items()}
    reply = after["Re: Отчёт за май"]
    assert before["Re: Отчёт за май"]["text"] is None and "вложении" in reply["text"]
    assert reply["reply_to_id"] == after["Отчёт за май"]["id"]
    assert [a["name"] for a in reply["extra"]["attachments"]] == ["Отчёт.pdf", "logo.png"]


def test_fr_ent_07_a_damaged_message_is_an_error(tmp_path: Path) -> None:
    write_mbox(tmp_path / "box.mbox", [first()])
    result = run(write_project(tmp_path, "box.mbox"), tmp_path / "storage")
    assert result.capture_dir, result.message
    message = result.capture_dir / "data/mail/box/000001.eml"
    message.chmod(0o644)
    message.write_bytes(message.read_bytes()[:-10])
    check = normalize_capture(result.capture_dir, discover_normalizers())
    assert check.status == "failed" and "000001.eml is damaged" in str(check.message)
