"""The text of PDF, DOCX, ODT and text files, read in a process of its own (FR-SRCH-02,
ADR-0046)."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from documents_fixture import document, docx, locked, odt, pdf, zipped
from maruvan_core import doctext
from maruvan_core.doctext import PAGE, TextReader, extract, format_of, parts_of
from maruvan_core.system import peak_memory


@pytest.fixture
def read(tmp_path: Path) -> Any:
    def of(name: str, data: bytes) -> doctext.DocumentText:
        path = tmp_path / name
        path.write_bytes(data)
        how = format_of(document(name, data))
        assert how is not None
        return extract(path, how)

    return of


def test_fr_srch_02_a_pdf_gives_its_text_page_by_page(read: Any) -> None:
    found = read("a.pdf", pdf("The keeper lit the lamp", "", "Журнал смотрителя маяка"))

    assert found.state == "read"
    assert found.text.split(PAGE) == ["The keeper lit the lamp", "", "Журнал смотрителя маяка"]


def test_a_word_that_the_end_of_a_line_cuts_is_one_word(read: Any) -> None:
    found = read("a.pdf", pdf("Электронная архи-\nвация и WARC-\nФормат, soft\u00adware"))

    assert found.text == "Электронная архивация и WARC-\nФормат, software"


def test_a_scan_has_no_text(read: Any) -> None:
    assert read("scan.pdf", pdf("", "")).state == "empty"


def test_one_damaged_page_does_not_hide_the_others(
    read: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypdf import PageObject

    original = PageObject.extract_text

    def torn(self: PageObject, *args: Any, **kwargs: Any) -> str:
        text = original(self, *args, **kwargs)
        if "torn" in text:
            raise KeyError("/Font")
        return text

    monkeypatch.setattr(PageObject, "extract_text", torn)
    assert read("a.pdf", pdf("one", "torn", "three")).text == f"one{PAGE}{PAGE}three"
    lost = read("b.pdf", pdf("torn"))
    assert (lost.state, lost.error) == ("failed", "KeyError: '/Font'")


def test_a_pdf_that_only_may_not_be_changed_is_read(read: Any) -> None:
    assert read("a.pdf", locked(pdf("Rules of the harbour"))).text == "Rules of the harbour"
    closed = read("b.pdf", locked(pdf("Rules of the harbour"), "secret"))
    assert (closed.state, closed.text) == ("failed", "")
    assert "password" in closed.error


def test_fr_srch_02_a_word_document(read: Any) -> None:
    body = (
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Lamp</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>19</w:t></w:r><w:r><w:t>01</w:t><w:tab/><w:t>oil</w:t></w:r></w:p>"
        "</w:tc></w:tr></w:tbl>"
        "<w:p><w:del><w:r><w:delText>deleted</w:delText></w:r></w:del>"
        "<w:r><w:instrText>PAGEREF</w:instrText></w:r>"
        "<mc:AlternateContent><mc:Choice><w:r><w:t>Box</w:t></w:r></mc:Choice>"
        "<mc:Fallback><w:r><w:t>Box again</w:t></w:r></mc:Fallback></mc:AlternateContent></w:p>"
    )
    found = read("a.docx", docx("Договор аренды", "маяка & пирса", body=body, notes="A footnote"))

    assert found.text.split("\n") == [
        *("Договор аренды", "маяка & пирса", "Lamp", "1901 oil", "Box", "A footnote"),
    ]


def test_fr_srch_02_an_opendocument_text(read: Any) -> None:
    body = (
        "<text:tracked-changes><text:p>deleted</text:p></text:tracked-changes>"
        "<text:h>Устав</text:h><text:p>Общие<text:s/>положения<text:line-break/>и "
        "<text:span>цели</text:span><office:annotation><text:p>note</text:p></office:annotation>"
        " общества</text:p>"
    )
    found = read("a.odt", odt("Последний абзац", body=body))

    assert found.text.split("\n") == ["Устав", "Общие положения и цели общества", "Последний абзац"]
    closed = read("b.odt", odt("x", manifest="<m><encryption-data/></m>"))
    assert closed.state == "failed" and "password" in closed.error


def test_a_text_in_its_encoding(read: Any) -> None:
    text = "Ночь прошла спокойно,\r\nогонь горел до утра."
    for encoding in ("utf-8", "cp1251", "koi8-r", "utf-16"):
        assert read("a.txt", text.encode(encoding)).text == text.replace("\r", ""), encoding
    assert read("a.txt", b"\x7fELF\0\0\0").state == "failed"


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.pdf", b"<html>404</html>"),
        ("a.pdf", b"%PDF-1.7\n" + b"\0" * 100),
        ("a.docx", b"\xd0\xcf\x11\xe0 an old document"),
        ("a.docx", zipped({"xl/workbook.xml": "<x/>"})),
        ("a.docx", zipped({"word/document.xml": "<w:p>"})),
        ("a.odt", zipped({"mimetype": "x"})),
        ("a.odt", b""),
    ],
)
def test_a_file_that_is_no_document_is_no_error(read: Any, name: str, data: bytes) -> None:
    found = read(name, data)
    assert (found.state, found.text) == ("failed", "")
    assert found.error


def test_a_text_is_cut_and_a_bomb_does_not_unpack(
    read: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctext, "MAX_CHARS", 1000)
    monkeypatch.setattr(doctext, "CHUNK", 1000)
    assert len(read("a.docx", docx(*["lamp"] * 9000)).text) <= 1000
    assert len(read("a.pdf", pdf(*["lamp " * 20] * 50)).text) == 1000
    assert len(read("a.txt", b"lamp " * 9000).text) == 1000
    monkeypatch.setattr(doctext, "MAX_XML", 5000)
    bomb = read("a.odt", odt("x", body="<text:p/>" * 9000))
    assert bomb.state == "failed" and "too large" in bomb.error


def test_xml_of_a_document_reads_no_other_file_and_does_not_grow(read: Any, tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("the word of the harbour")
    space = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    grows = "".join(f'<!ENTITY e{n} "{f"&e{n - 1};" * 10}">' for n in range(1, 10))
    for entities, word in (
        (f'<!ENTITY x SYSTEM "{secret.as_uri()}">', "&x;"),
        (f'<!ENTITY e0 "wave ">{grows}', "&e9;"),
    ):
        xml = (
            f'<?xml version="1.0"?><!DOCTYPE d [{entities}]><w:document {space}><w:body>'
            f"<w:p><w:r><w:t>{word}</w:t></w:r></w:p></w:body></w:document>"
        )
        got = read("a.docx", zipped({"word/document.xml": xml}))
        assert (got.state, got.text) == ("failed", "")


def test_which_files_are_documents() -> None:
    def of(name: str, mime: str | None = None) -> str | None:
        one = document(name, b"x")
        one["file"]["mime"] = mime
        return format_of(one)

    names = ("a.PDF", "a.docx", "a.odt", "a.txt", "README.md")
    assert [of(name) for name in names] == ["pdf", "docx", "odt", "text", "text"]
    # the name says more than the server, which calls every file it does not know a text
    others = ("a.csv", "a.json", "a.py", "a.log", "a.doc", "a.jpg", "a.exe", "a.zip")
    assert [of(name, "text/plain") for name in others] == [None] * len(others)
    assert of("report", "application/pdf") == "pdf"
    assert of("LICENSE", "text/plain; charset=utf-8") == "text"
    assert of("report") is None
    assert format_of({"kind": "file", "title": "a.pdf", "file": None}) is None


def test_parts_of_a_long_text() -> None:
    assert parts_of(f"one{PAGE}two") == (["one", "two"], True)
    assert parts_of("one") == (["one"], False)
    lines = [f"line {n} " + "x" * 100 for n in range(200)]
    parts, paged = parts_of("\n".join(lines))
    assert not paged
    assert "\n".join(parts) == "\n".join(lines)
    assert all(3000 <= len(part) < 3200 for part in parts[:-1])


# --- the process ----------------------------------------------------------------------------


def write(folder: Path, name: str, data: bytes) -> Path:
    path = folder / name
    path.write_bytes(data)
    return path


def test_one_process_reads_document_after_document(tmp_path: Path) -> None:
    first = write(tmp_path, "a.pdf", pdf("The lamp"))
    broken = write(tmp_path, "b.pdf", b"nothing")
    last = write(tmp_path, "c.docx", docx("Маяк"))
    with TextReader() as reader:
        assert reader.read(first, "pdf").text == "The lamp"
        process = reader._process
        assert process is not None
        assert reader.read(broken, "pdf").state == "failed"
        assert reader.read(tmp_path / "gone.pdf", "pdf").state == "failed"
        assert reader.read(last, "docx").text == "Маяк"
        assert reader._process is process
    assert process.poll() is not None  # nothing stays behind


CHILD = """
import sys, time
from maruvan_core import doctext
doctext.HARD_SECONDS, doctext.MAX_MEMORY = {seconds}, {memory}
kept = []
def slow(stream, enough):
    while True:
        {what}
doctext._READERS["pdf"] = slow
doctext.main()
"""


@pytest.mark.parametrize(
    ("seconds", "memory", "what"),
    [
        (0.3, 1 << 40, "sum(range(1000))"),
        (60, 1 << 28, "kept.append(bytearray(b'x' * (1 << 24))); time.sleep(0.01)"),
    ],
    ids=["time", "memory"],
)
def test_a_document_that_takes_too_much_ends_only_its_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: float, memory: int, what: str
) -> None:
    """A PDF from the network must not stop the search, nor take the memory of the computer."""
    program = tmp_path / "child.py"
    program.write_text(CHILD.format(seconds=seconds, memory=memory, what=what))
    original = subprocess.Popen

    def popen(args: list[str], **kwargs: Any) -> Any:
        return original([sys.executable, str(program)], **kwargs)

    path = write(tmp_path, "a.pdf", pdf("x"))
    note = write(tmp_path, "b.txt", b"The next one")
    with TextReader() as reader:
        monkeypatch.setattr(subprocess, "Popen", popen)
        started = time.monotonic()
        found = reader.read(path, "pdf")
        assert (found.state, found.error) == ("failed", "it took too much time or memory")
        assert time.monotonic() - started < 20
        monkeypatch.undo()
        assert reader.read(note, "text").text == "The next one"


def test_a_long_pdf_keeps_the_pages_that_were_read(tmp_path: Path) -> None:
    asked = iter([False, False, True])
    path = write(tmp_path, "a.pdf", pdf("one", "two", "three", "four"))
    assert extract(path, "pdf", lambda: next(asked)).text == PAGE.join(("one", "two", "three"))


def test_the_process_gets_no_secrets_and_no_modules_of_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pypdf.py").write_text("raise SystemExit('planted')")
    monkeypatch.setenv("MARUVAN_CRED_X", "secret")
    seen: dict[str, Any] = {}
    original = subprocess.Popen

    def popen(args: list[str], **kwargs: Any) -> Any:
        seen.update(kwargs["env"])
        return original(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    with TextReader() as reader:
        assert reader.read(write(tmp_path, "a.pdf", pdf("The lamp")), "pdf").text == "The lamp"
    assert "MARUVAN_CRED_X" not in seen and "PATH" in seen


def test_the_peak_of_the_memory() -> None:
    assert 1 << 20 < peak_memory() < 1 << 40
