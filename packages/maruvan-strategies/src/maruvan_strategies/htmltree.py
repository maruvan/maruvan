"""A small DOM over the standard HTML parser, for strategies that read known markup.

Enough to select elements by tag and class, read text and attributes and serialize a
fragment back, without a third-party parser. ``sanitize`` keeps the formatting of a
fragment and drops scripts, event handlers and unknown tags (FR-ENT-04).
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser

from .attributes import attributes

VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track"}
    | {"wbr"}
)
DROPPED = frozenset({"script", "style", "template", "noscript", "svg"})
SAFE_TAGS = frozenset(
    {"a", "b", "strong", "i", "em", "u", "s", "del", "ins", "code", "pre", "blockquote", "br"}
    | {"p", "ul", "ol", "li", "sub", "sup", "mark", "span"}
)
SAFE_SCHEMES = ("http://", "https://", "tg://", "mailto:")
_CSS_URL = re.compile(r"""url\(\s*(['"]?)([^'")]+)\1\s*\)""", re.IGNORECASE)


@dataclass(eq=False)
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Node | str] = field(default_factory=list)
    parent: Node | None = None

    @property
    def classes(self) -> frozenset[str]:
        return frozenset(self.attrs.get("class", "").split())

    def has_class(self, name: str) -> bool:
        return name in self.classes

    def get(self, name: str) -> str | None:
        return self.attrs.get(name)

    def iter(self) -> Iterator[Node]:
        """Descendant elements, depth first, in document order."""
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.iter()

    def find_all(self, tag: str | None = None, cls: str | None = None) -> list[Node]:
        return [
            node
            for node in self.iter()
            if (tag is None or node.tag == tag) and (cls is None or cls in node.classes)
        ]

    def find(self, tag: str | None = None, cls: str | None = None) -> Node | None:
        return next(
            (
                node
                for node in self.iter()
                if (tag is None or node.tag == tag) and (cls is None or cls in node.classes)
            ),
            None,
        )

    def inside(self, cls: str, stop: Node | None = None) -> bool:
        """True if an ancestor up to ``stop`` (exclusive) has the class."""
        node = self.parent
        while node is not None and node is not stop:
            if cls in node.classes:
                return True
            node = node.parent
        return False

    def text(self) -> str:
        """Visible text: ``<br>`` is a line break, scripts and styles are skipped."""
        parts: list[str] = []
        self._text(parts)
        return re.sub(r"[ \t\r\f\v]+", " ", "".join(parts)).strip()

    def _text(self, parts: list[str]) -> None:
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag == "br":
                parts.append("\n")
            elif child.tag not in DROPPED:
                child._text(parts)

    def css_urls(self) -> list[str]:
        """URLs of ``url(...)`` in the ``style`` attribute, such as a background image."""
        return [match.group(2) for match in _CSS_URL.finditer(self.attrs.get("style", ""))]

    def inner_html(self) -> str:
        return "".join(_serialize(child) for child in self.children)


def parse(text: str) -> Node:
    builder = _Builder()
    builder.feed(text)
    builder.close()
    return builder.root


def sanitize(node: Node) -> str:
    """The content of ``node`` as safe HTML: formatting kept, links only to safe schemes."""
    return "".join(_safe(child) for child in node.children)


def _safe(item: Node | str) -> str:
    if isinstance(item, str):
        return html.escape(item, quote=False)
    if item.tag in DROPPED:
        return ""
    inner = "".join(_safe(child) for child in item.children)
    if item.tag not in SAFE_TAGS:
        return inner  # unknown wrappers are unwrapped, their text stays
    if item.tag == "br":
        return "<br>"
    attrs = ""
    href = item.attrs.get("href", "").strip()
    if item.tag == "a" and href.lower().startswith(SAFE_SCHEMES):
        attrs = f' href="{html.escape(href)}" rel="nofollow noopener"'
    return f"<{item.tag}{attrs}>{inner}</{item.tag}>"


def _serialize(item: Node | str) -> str:
    if isinstance(item, str):
        return html.escape(item, quote=False)
    attrs = "".join(
        f' {name}="{html.escape(value)}"' if value else f" {name}"
        for name, value in item.attrs.items()
    )
    if item.tag in VOID:
        return f"<{item.tag}{attrs}>"
    inner = "".join(_serialize(child) for child in item.children)
    return f"<{item.tag}{attrs}>{inner}</{item.tag}>"


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self._stack = [self.root]

    def _element(self, tag: str, attrs: list[tuple[str, str | None]]) -> Node:
        found = {name: value or "" for name, value in attributes(self, attrs)}
        node = Node(tag, found, parent=self._stack[-1])
        self._stack[-1].children.append(node)
        return node

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = self._element(tag, attrs)
        if tag not in VOID:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._element(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return
        # an end tag without a start tag is ignored, as browsers do

    def handle_data(self, data: str) -> None:
        self._stack[-1].children.append(data)
