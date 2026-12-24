"""A document with headings, lists, tables and pictures as data (ADR-0042).

:mod:`.richtext` has the short texts of messages; this is the same idea for a whole page: the
interface gets a tree of nodes, never HTML, and makes its own elements from it (NFR-SEC-02). A
script, a style or an event handler cannot be said in it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser
from typing import Literal

from markdown_it import MarkdownIt

from .richtext import _SPACE, DROPPED, MARKS, SCHEMES, Mark, Run, from_text

NodeKind = Literal[
    "text", "heading", "code", "quote", "list", "item", "table", "row", "cell", "image", "rule"
]

BOXES: dict[str, NodeKind] = {
    "blockquote": "quote",
    "ul": "list",
    "ol": "list",
    "li": "item",
    "table": "table",
    "tr": "row",
    "td": "cell",
    "th": "cell",
}
"""Elements that hold others."""
PARENTS: dict[NodeKind, NodeKind] = {"item": "list", "row": "table", "cell": "row"}
"""What an element has to be in; anywhere else its content stands on its own."""
HEADINGS = {f"h{level}": level for level in range(1, 7)}
BREAKS = frozenset(
    {
        "p", "div", "section", "article", "aside", "header", "footer", "main", "nav", "figure",
        "figcaption", "address", "details", "summary", "dl", "dt", "dd", "center", "form",
        "fieldset", "caption", "thead", "tbody", "tfoot",
    }
)  # fmt: skip
"""Elements that begin and end a paragraph."""
MAX_DEPTH = 24
"""Boxes inside each other; what is deeper goes on in the last one."""

Resolve = Callable[[str], str | None]
"""The entity that an address inside the capture names."""


@dataclass
class Node:
    kind: NodeKind
    runs: list[Run] = field(default_factory=list)
    """The words of a text, a heading or a code block."""
    children: list[Node] = field(default_factory=list)
    level: int = 0
    """Of a heading, 1 to 6."""
    ordered: bool = False
    start: int = 1
    header: bool = False
    """A cell that names its column or row."""
    item: str | None = None
    """The entity of a picture."""

    @property
    def text(self) -> str:
        return "".join(run.text for run in self.runs)


def from_markdown(text: str, resolve: Resolve = lambda _: None) -> list[Node]:
    """The nodes of a Markdown text (CommonMark with tables), HTML in it included."""
    markdown = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    return from_html(markdown.render(text), resolve)


def from_html(html: str, resolve: Resolve = lambda _: None) -> list[Node]:
    """The nodes of an HTML fragment. ``resolve`` finds what a relative address names. A
    picture from elsewhere is a link to it: the interface asks no other host."""
    reader = _Reader(resolve)
    reader.feed(html)
    reader.close()
    return _tidy(reader.root.children)


class _Reader(HTMLParser):
    def __init__(self, resolve: Resolve) -> None:
        super().__init__(convert_charrefs=True)
        self.resolve = resolve
        self.root = Node("text")
        self.boxes: list[tuple[str, Node]] = [("", self.root)]
        self.ignored: dict[str, int] = {}
        """Open elements that are too deep, or not where they belong, to be a box."""
        self.leaf: Node | None = None
        """What takes the words; None: the next word begins a paragraph."""
        self.marks: dict[Mark, int] = {}
        self.links: list[tuple[str | None, str | None]] = []
        self.dropped = 0

    # --- tags -----------------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag in DROPPED:
            self.dropped += 1
        elif self.dropped:
            return
        elif tag in MARKS:
            self.marks[MARKS[tag]] = self.marks.get(MARKS[tag], 0) + 1
        elif tag in BOXES:
            self._open(tag, values)
        elif tag in HEADINGS:
            self._begin(Node("heading", level=HEADINGS[tag]))
        elif tag == "pre":
            self._begin(Node("code"))
        elif tag in BREAKS:
            self.leaf = None
        elif tag == "hr":
            self._begin(Node("rule"))
            self.leaf = None
        elif tag == "br":
            self._add("\n")
        elif tag == "a":
            self.links.append(self._target(values.get("href", "")))
        elif tag == "img":
            self._image(values)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "hr", "img"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in DROPPED:
            self.dropped = max(0, self.dropped - 1)
        elif self.dropped:
            return
        elif tag in MARKS:
            self.marks[MARKS[tag]] = max(0, self.marks.get(MARKS[tag], 0) - 1)
        elif tag in BOXES:
            self.leaf = None
            if self.ignored.get(tag):
                self.ignored[tag] -= 1
            elif any(name == tag for name, _ in self.boxes):
                while self.boxes.pop()[0] != tag:
                    pass
        elif tag in HEADINGS or tag == "pre" or tag in BREAKS:
            self.leaf = None
        elif tag == "a" and self.links:
            self.links.pop()

    def handle_data(self, data: str) -> None:
        if self.leaf is not None and self.leaf.kind == "code":
            self._add(data)
            return
        text = _SPACE.sub(" ", data)
        if self.leaf is None or self._ends_with(" ", "\n"):
            text = text.removeprefix(" ")
        self._add(text)

    # --- nodes ----------------------------------------------------------------------------

    def _open(self, tag: str, values: dict[str, str]) -> None:
        self.leaf = None
        kind = BOXES[tag]
        parent = PARENTS.get(kind)
        if parent is not None:
            # an item ends the one before it, whose end tag may be left out
            place = len(self.boxes) - 1
            while place and self.boxes[place][1].kind not in (parent, "table", "list", "quote"):
                place -= 1
            if self.boxes[place][1].kind == parent:
                del self.boxes[place + 1 :]
            else:
                parent = "quote"  # not where it belongs
        if parent == "quote" or len(self.boxes) > MAX_DEPTH:
            self.ignored[tag] = self.ignored.get(tag, 0) + 1
            return
        start = values.get("start", "")
        node = Node(
            kind,
            ordered=tag == "ol",
            start=int(start) if start.isdecimal() and len(start) < 10 else 1,
            header=tag == "th",
        )
        self.boxes[-1][1].children.append(node)
        self.boxes.append((tag, node))

    def _begin(self, node: Node) -> None:
        self.boxes[-1][1].children.append(node)
        self.leaf = node

    def _image(self, values: dict[str, str]) -> None:
        href, item = self._target(values.get("src", ""))
        words = values.get("alt", "").strip()
        if item is not None:
            leaf, self.leaf = self.leaf, None
            self._begin(Node("image", [Run(words)] if words else [], item=item))
            # the words after it go on in a paragraph of their own
            self.leaf = leaf if leaf is not None and leaf.kind in ("heading", "code") else None
        elif words or href:
            self._add(words or str(href), (href, None))

    def _target(self, address: str) -> tuple[str | None, str | None]:
        """What a link opens: an address on the web, or an entity of the capture."""
        address = address.strip()
        if address.lower().startswith(SCHEMES):
            return address, None
        if not address or address.startswith("#"):
            return None, None
        return None, self.resolve(address)

    def _ends_with(self, *ends: str) -> bool:
        runs = self.leaf.runs if self.leaf is not None else []
        return not runs or runs[-1].text.endswith(ends)

    def _add(self, text: str, link: tuple[str | None, str | None] | None = None) -> None:
        if self.dropped or not text:
            return
        if self.leaf is None:
            if not text.strip():
                return
            self._begin(Node("text"))
        assert self.leaf is not None
        code = self.leaf.kind == "code"
        marks = tuple(sorted(m for m, count in self.marks.items() if count and not code))
        href, item = link or (self.links[-1] if self.links else (None, None))
        run = Run(text, marks, href, item)
        runs = self.leaf.runs
        if runs and replace(runs[-1], text="") == replace(run, text=""):
            runs[-1] = replace(run, text=runs[-1].text + text)
        else:
            runs.append(run)


def _tidy(nodes: list[Node]) -> list[Node]:
    """Without what is empty, and with links where a text has a bare address."""
    kept = []
    for node in nodes:
        node.children = _tidy(node.children)
        if node.kind == "code":
            if node.text.strip():
                node.runs = [Run(node.text.strip("\n"))]
                kept.append(node)
            continue
        if node.kind in ("text", "heading"):
            node.runs = _trimmed(node.runs)
        if node.runs or node.children or node.kind in ("image", "rule", "cell"):
            kept.append(node)
    return kept


def _trimmed(runs: list[Run]) -> list[Run]:
    while runs and not runs[0].text.strip():
        del runs[0]
    while runs and not runs[-1].text.strip():
        del runs[-1]
    if not runs:
        return []
    runs[0] = replace(runs[0], text=runs[0].text.lstrip())
    runs[-1] = replace(runs[-1], text=runs[-1].text.rstrip())
    return [part for run in runs for part in _linked(run)]


def _linked(run: Run) -> list[Run]:
    if run.href or run.item or "code" in run.marks or "://" not in run.text:
        return [run]
    # white space at the ends of a run is a part of the sentence
    body = run.text.strip()
    start = run.text.index(body)
    around = run.text[:start], run.text[start + len(body) :]
    found = [part for block in from_text(body) for part in block.runs]
    parts = [Run(around[0]), *found, Run(around[1])]
    return [replace(run, text=part.text, href=part.href) for part in parts if part.text]


__all__ = ["Node", "from_html", "from_markdown"]
