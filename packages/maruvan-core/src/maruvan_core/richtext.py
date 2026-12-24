"""The formatted text of an entity as data: blocks, runs of text, marks and links (ADR-0041).

``content_html`` was sanitized when the entity was made (FR-ENT-04), but a capture may come
from somebody else (FR-IMP-06). The interface never puts saved HTML into its pages
(NFR-SEC-02): it gets the text in this form, in which a script or an event handler cannot be
said, and makes its own elements from it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from typing import Literal

Mark = Literal["bold", "italic", "underline", "strike", "code", "found"]
BlockKind = Literal["text", "quote", "code"]

MARKS: dict[str, Mark] = {
    "b": "bold",
    "strong": "bold",
    "i": "italic",
    "em": "italic",
    "u": "underline",
    "ins": "underline",
    "s": "strike",
    "del": "strike",
    "strike": "strike",
    "code": "code",
}
BLOCKS: dict[str, BlockKind] = {
    "p": "text",
    "div": "text",
    "ul": "text",
    "ol": "text",
    "blockquote": "quote",
    "pre": "code",
}
DROPPED = frozenset({"script", "style", "template", "noscript", "svg", "title"})
SCHEMES = ("http://", "https://", "mailto:")
"""Links to anything else, such as ``javascript:``, become plain text."""
_SPACE = re.compile(r"[ \t\r\n\f]+")
"""White space of HTML: a no-break space is not a part of it."""
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_TAIL = ".,;:!?…»”’"


@dataclass(frozen=True)
class Run:
    text: str
    marks: tuple[Mark, ...] = ()
    href: str | None = None
    item: str | None = None
    """The entity of the capture that a link opens, where the reader knows it."""


@dataclass
class Block:
    kind: BlockKind = "text"
    runs: list[Run] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(run.text for run in self.runs)


def from_html(html: str) -> list[Block]:
    """The blocks of an HTML fragment. A line break is ``\\n`` in the text of a run."""
    parser = _Parser()
    parser.feed(html)
    parser.close()
    return parser.finish()


def from_text(text: str) -> list[Block]:
    """The blocks of a plain text, in which web addresses become links."""
    block = Block()
    position = 0
    for found in _URL.finditer(text):
        url = found.group().rstrip(_TAIL)
        if url.endswith(")") and "(" not in url:
            url = url[:-1]
        end = found.start() + len(url)
        block.runs += [Run(text[position : found.start()]), Run(url, href=url)]
        position = end
    block.runs.append(Run(text[position:]))
    return _trimmed([block])


def with_found(
    blocks: list[Block], places: Callable[[str], Iterator[tuple[int, int]]]
) -> list[Block]:
    """The same blocks with the mark ``found`` on the places of each text that ``places``
    names."""
    return [
        Block(block.kind, [part for run in block.runs for part in _split(run, places)])
        for block in blocks
    ]


def _split(run: Run, places: Callable[[str], Iterator[tuple[int, int]]]) -> Iterator[Run]:
    position = 0
    for start, end in places(run.text):
        if start > position:
            yield replace(run, text=run.text[position:start])
        yield replace(run, text=run.text[start:end], marks=(*run.marks, "found"))
        position = end
    if position < len(run.text):
        yield replace(run, text=run.text[position:])


class _Parser(HTMLParser):
    """Reads tags one by one and keeps only counters of what is open: a tag that is never
    closed, or nested a million times, does no harm."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks = [Block()]
        self.marks: dict[Mark, int] = {}
        self.open: list[BlockKind] = []
        self.links: list[str | None] = []
        self.dropped = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in DROPPED:
            self.dropped += 1
        elif tag in MARKS:
            mark = MARKS[tag]
            self.marks[mark] = self.marks.get(mark, 0) + 1
        elif tag in BLOCKS:
            self.open.append(BLOCKS[tag])
            self._start_block()
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            self.links.append(href if href.lower().startswith(SCHEMES) else None)
        elif tag == "br":
            self._add("\n")
        elif tag == "li":
            self._new_line()
            self._add("• ")

    def handle_endtag(self, tag: str) -> None:
        if tag in DROPPED:
            self.dropped = max(0, self.dropped - 1)
        elif tag in MARKS:
            mark = MARKS[tag]
            self.marks[mark] = max(0, self.marks.get(mark, 0) - 1)
        elif tag in BLOCKS:
            if BLOCKS[tag] in self.open:
                # what was left open inside ends with it
                while self.open.pop() != BLOCKS[tag]:
                    pass
            self._start_block()
        elif tag == "a" and self.links:
            self.links.pop()
        elif tag == "li":
            self._new_line()

    def handle_data(self, data: str) -> None:
        if self.blocks[-1].kind == "code":
            self._add(data)
            return
        text = _SPACE.sub(" ", data)
        if self._ends_with(" ", "\n"):
            text = text.removeprefix(" ")
        self._add(text)

    def finish(self) -> list[Block]:
        return _trimmed(self.blocks)

    def _start_block(self) -> None:
        kinds = set(self.open)
        kind: BlockKind = "code" if "code" in kinds else "quote" if "quote" in kinds else "text"
        self.blocks.append(Block(kind))

    def _ends_with(self, *ends: str) -> bool:
        runs = self.blocks[-1].runs
        return not runs or runs[-1].text.endswith(ends)

    def _new_line(self) -> None:
        if not self._ends_with("\n"):
            self._add("\n")

    def _add(self, text: str) -> None:
        if not text or self.dropped:
            return
        block = self.blocks[-1]
        marks = tuple(
            mark for mark, count in self.marks.items() if count and mark != block.kind
        )  # the text of a code block is code already
        run = Run(text, tuple(sorted(marks)), self.links[-1] if self.links else None)
        last = block.runs[-1] if block.runs else None
        if last is not None and (last.marks, last.href) == (run.marks, run.href):
            block.runs[-1] = replace(last, text=last.text + text)
        else:
            block.runs.append(run)


def _trimmed(blocks: list[Block]) -> list[Block]:
    """Without empty blocks and without white space around each."""
    kept = []
    for block in blocks:
        runs = [run for run in block.runs if run.text]
        while runs and not runs[0].text.strip():
            del runs[0]
        while runs and not runs[-1].text.strip():
            del runs[-1]
        if not runs:
            continue
        # the first line of a code block may be indented
        runs[0] = replace(runs[0], text=runs[0].text.lstrip("\n" if block.kind == "code" else None))
        runs[-1] = replace(runs[-1], text=runs[-1].text.rstrip())
        kept.append(Block(block.kind, runs))
    return kept
