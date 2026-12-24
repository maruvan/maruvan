"""The text of saved documents, for the search (FR-SRCH-02, ADR-0046).

PDF, DOCX, ODT, plain text and Markdown. The files come from the network, and a PDF can be
made to take all the time and memory there is, so nothing here runs in the process that asks:
:class:`TextReader` starts ``python -m maruvan_core.doctext`` and gives it one file after the
other. That process watches its own processor time and memory and ends when there is too much
of either; the document then has no text, and the next one gets a new process.

A PDF gives its text page by page, with :data:`PAGE` between them, so a result can name the
page. Pictures of text have no text: nothing is recognized here.
"""

from __future__ import annotations

import codecs
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Literal, get_args
from xml.etree.ElementTree import XMLParser

from .encoding import decode, text_encoding
from .file_types import BY_EXTENSION, extension_of, file_name, mime_of, type_of
from .recorded import ReadingStopped, place_of
from .system import peak_memory
from .tools import tool_environment

READER = 1
"""Version of the rules here: texts that other rules have read are read again."""
MAX_CHARS = 5_000_000
"""Text of one document, about two thousand pages; the rest is not searched."""
PAGE = "\f"
"""Between the pages of a PDF."""
SOFT_SECONDS = 60.0
"""Processor time after which a PDF is left with the pages that are read."""
HARD_SECONDS = 90.0
"""Processor time after which the process ends itself, for a page that never ends."""
LOST_SECONDS = 600.0
"""Time on the clock after which the process is ended, for a disk that does not answer."""
MAX_MEMORY = 1 << 30
USED_MEMORY = MAX_MEMORY // 4
"""A process that took more is not given another document: its peak would count for that one."""
MAX_XML = 1 << 28
"""Unpacked bytes of the text of a DOCX or an ODT."""
CHUNK = 1 << 16
PART_CHARS = 3000
"""Of a document that has no pages: the search looks for the best part of a long text."""
WATCH_EVERY = 0.1

Format = Literal["pdf", "docx", "odt", "text"]
State = Literal["read", "empty", "failed", "unread"]
"""``empty``: the document has no text, such as a scan."""

_BY_EXTENSION: dict[str, Format] = {
    "pdf": "pdf",
    "docx": "docx",
    "docm": "docx",
    "dotx": "docx",
    "odt": "odt",
    "ott": "odt",
    "txt": "text",
    "text": "text",
    "md": "text",
    "markdown": "text",
    "mdown": "text",
}
_BY_MIME: dict[str, Format] = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.oasis.opendocument.text": "odt",
    "text/plain": "text",
    "text/markdown": "text",
}
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SPACE = re.compile(r"[^\S\n]+")
_LINES = re.compile(r" ?\n[ \n]*")
_BROKEN_WORD = re.compile(r"(?<=[^\W\d_])[-\u00ad\u2010] ?\n ?(?=[a-zа-яё])")
_SURROGATE = re.compile("[\ud800-\udfff]")


@dataclass(frozen=True)
class DocumentText:
    state: State
    text: str = ""
    error: str = ""


def format_of(entity: dict[str, Any]) -> Format | None:
    """How the saved file of an entity is read, also one that only a WARC record has; ``None``
    when its text is not searched: a program, a table and a log are texts as well, but not to
    be read. The name says more than the type that a server gave."""
    place = place_of(entity)
    if place is None or not place.sha256:
        return None
    extension = extension_of(file_name(entity))
    if extension in BY_EXTENSION or extension in _BY_EXTENSION or type_of(entity) == "program":
        return _BY_EXTENSION.get(extension)
    return _BY_MIME.get((mime_of(entity) or "").partition(";")[0].strip().lower())


def parts_of(text: str) -> tuple[list[str], bool]:
    """The pages of a text and ``True``, or parts of about a page when it has no pages."""
    if PAGE in text:
        return text.split(PAGE), True
    parts, start = [], 0
    while len(text) - start > PART_CHARS:
        end = text.find("\n", start + PART_CHARS)
        if end < 0:
            break
        parts.append(text[start:end])
        start = end + 1
    return [*parts, text[start:]], False


# --- in the process that asks ---------------------------------------------------------------


class TextReader:
    """Reads documents in a process of its own, which starts with the first of them."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._stopped = False

    def __enter__(self) -> TextReader:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def read(self, path: Path, how: Format) -> DocumentText:
        """The text of a file. A document that cannot be read is not an error here, but
        :meth:`stop` is: :class:`ReadingStopped`."""
        if self._stopped:
            raise ReadingStopped
        request = json.dumps({"path": str(path), "format": how}).encode() + b"\n"
        process = self._process or self._start()
        assert process.stdin is not None and process.stdout is not None
        clock = threading.Timer(LOST_SECONDS, process.kill)
        clock.daemon = True
        clock.start()
        try:
            with suppress(OSError):  # it ended before it was asked: there is no answer below
                process.stdin.write(request)
                process.stdin.flush()
            answer = process.stdout.readline()
        except BaseException:
            self.close()  # Ctrl+C: the answer to this document must not go to the next one
            raise
        finally:
            clock.cancel()
        if not answer.endswith(b"\n"):
            self.close()
            if self._stopped:
                raise ReadingStopped
            return DocumentText("failed", error="it took too much time or memory")
        found = json.loads(answer)
        if found["used"]:
            self.close()
        return DocumentText(found["state"], found["text"], found["error"])

    def stop(self) -> None:
        """From another thread: end the reading now, which :meth:`read` answers with an error."""
        self._stopped = True
        process = self._process
        if process is not None:
            process.kill()

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                with suppress(OSError):
                    stream.close()

    def _start(self) -> subprocess.Popen[bytes]:
        low = 0
        if sys.platform == "win32":
            low = subprocess.BELOW_NORMAL_PRIORITY_CLASS
        # -P: the folder that the user is in is no place for modules
        self._process = subprocess.Popen(
            [sys.executable, "-P", "-m", "maruvan_core.doctext"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=tool_environment(),
            creationflags=low,
        )
        return self._process


# --- in the process that reads --------------------------------------------------------------


def extract(path: Path, how: Format, enough: Callable[[], bool] = lambda: False) -> DocumentText:
    """The text of a file. When ``enough`` says so, a PDF is left with the pages it has."""
    try:
        with path.open("rb") as stream:
            text = _READERS[how](stream, enough)
    except Exception as exc:  # a damaged file raises anything
        return DocumentText("failed", error=f"{type(exc).__name__}: {exc}"[:500])
    text = text[:MAX_CHARS]
    return DocumentText("read" if text.strip(f"{PAGE}\n ") else "empty", text)


def _tidy(text: str) -> str:
    """Words that a line break cuts are put together; the lines stay."""
    text = _SPACE.sub(" ", _CONTROL.sub(" ", _BROKEN_WORD.sub("", text)))
    return _LINES.sub("\n", _SURROGATE.sub("\ufffd", text.replace("\u00ad", ""))).strip()


def _pdf(stream: IO[bytes], enough: Callable[[], bool]) -> str:
    from pypdf import PasswordType, PdfReader

    reader = PdfReader(stream)
    # a PDF that only may not be printed or changed opens without a password, as in any viewer
    if reader.is_encrypted and reader.decrypt("") == PasswordType.NOT_DECRYPTED:
        raise ValueError("a password is needed to open it")
    pages: list[str] = []
    size, problem = 0, None
    for page in reader.pages:
        try:
            pages.append(_tidy(page.extract_text()))
        except MemoryError:
            raise
        except Exception as exc:  # one damaged page: the others have their text
            pages.append("")
            problem = exc
        size += len(pages[-1]) + 1
        if size > MAX_CHARS or enough():
            break
    if problem is not None and not any(pages):
        raise problem
    return PAGE.join(pages)


class _Words:
    """Takes the text out of the XML of a document while it is parsed."""

    def __init__(self, skipped: frozenset[str], signs: dict[str, str], ends: frozenset[str]):
        self.skipped, self.signs, self.ends = skipped, signs, ends
        self.parts: list[str] = []
        self.size = 0
        self.inside = 0

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        if self.inside or tag in self.skipped:
            self.inside += 1
        elif tag in self.signs:
            self._add(self.signs[tag])

    def end(self, tag: str) -> None:
        if self.inside:
            self.inside -= 1
        elif tag in self.ends:
            self._add("\n")

    def data(self, text: str) -> None:
        if not self.inside:
            self._add(text)

    def close(self) -> str:
        return "".join(self.parts)

    def _add(self, text: str) -> None:
        self.parts.append(text)
        self.size += len(text)


def _xml(archive: zipfile.ZipFile, name: str, words: _Words) -> str:
    """The text of one part of a document."""
    parser = XMLParser(target=words)
    read = 0
    with archive.open(name) as part:
        while words.size <= MAX_CHARS and (chunk := part.read(CHUNK)):
            read += len(chunk)
            if read > MAX_XML:
                raise ValueError(f"{name} is too large")
            parser.feed(chunk)
    if words.size > MAX_CHARS:
        return words.close()  # the rest is not searched
    return str(parser.close())


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_STRICT_W = "{http://purl.oclc.org/ooxml/wordprocessingml/main}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_WORD_PART = re.compile(r"word/(document\d*|footnotes\d*|endnotes\d*)\.xml")


def _both(*names: str) -> Iterator[str]:
    for name in names:
        yield _W + name
        yield _STRICT_W + name


def _docx(stream: IO[bytes], enough: Callable[[], bool]) -> str:
    with zipfile.ZipFile(stream) as archive:
        parts = sorted(name for name in archive.namelist() if _WORD_PART.fullmatch(name))
        if not any(name.startswith("word/document") for name in parts):
            raise ValueError("it is not a Word document")
        texts = [
            _xml(
                archive,
                name,
                _Words(
                    # what was deleted, codes of fields, and a drawing in its older form too
                    skipped=frozenset((*_both("delText", "instrText"), f"{_MC}Fallback")),
                    signs=dict.fromkeys(_both("tab", "br", "cr"), " "),
                    ends=frozenset(_both("p")),
                ),
            )
            for name in parts
        ]
    return _tidy("\n".join(texts))


def _odt(stream: IO[bytes], enough: Callable[[], bool]) -> str:
    with zipfile.ZipFile(stream) as archive:
        if "META-INF/manifest.xml" in archive.namelist():
            with archive.open("META-INF/manifest.xml") as manifest:
                if b"encryption-data" in manifest.read(MAX_XML):
                    raise ValueError("a password is needed to open it")
        text = _xml(
            archive,
            "content.xml",
            _Words(
                skipped=frozenset((f"{_TEXT}tracked-changes", f"{_OFFICE}annotation")),
                signs=dict.fromkeys((f"{_TEXT}{one}" for one in ("s", "tab", "line-break")), " "),
                ends=frozenset((f"{_TEXT}p", f"{_TEXT}h")),
            ),
        )
    return _tidy(text)


def _text(stream: IO[bytes], enough: Callable[[], bool]) -> str:
    data = stream.read(4 * MAX_CHARS)
    if b"\0" in data[:CHUNK] and not data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ValueError("it is not a text")
    return _tidy(decode(data, text_encoding(data)))


_READERS: dict[Format, Callable[[IO[bytes], Callable[[], bool]], str]] = {
    "pdf": _pdf,
    "docx": _docx,
    "odt": _odt,
    "text": _text,
}


class _Watch:
    """Ends this process when a document takes too much time or memory."""

    def __init__(self) -> None:
        self.started: float | None = None
        threading.Thread(target=self._work, daemon=True).start()

    def enough(self) -> bool:
        return self.started is not None and time.process_time() - self.started > SOFT_SECONDS

    def _work(self) -> None:
        while True:
            time.sleep(WATCH_EVERY)
            started = self.started
            if started is None:
                continue
            if time.process_time() - started > HARD_SECONDS or peak_memory() > MAX_MEMORY:
                os._exit(1)


def main() -> None:
    """Answers each line of the standard input, a file, with a line: its text."""
    logging.disable(logging.CRITICAL)  # pypdf has much to say about damaged files
    answers = sys.stdout.buffer
    sys.stdout = sys.stderr  # nothing else may come between the answers
    if sys.platform != "win32":
        with suppress(OSError):
            os.nice(10)
    watch = _Watch()
    for line in sys.stdin.buffer:
        request = json.loads(line)
        how = request["format"]
        assert how in get_args(Format)
        watch.started = time.process_time()
        found = extract(Path(request["path"]), how, watch.enough)
        watch.started = None
        used = peak_memory() > USED_MEMORY
        answer = {"state": found.state, "text": found.text, "error": found.error, "used": used}
        answers.write(json.dumps(answer).encode() + b"\n")
        answers.flush()


if __name__ == "__main__":
    main()
