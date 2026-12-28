"""Changing one part of a project file and keeping the rest as the user wrote it (FR-PRJ-03).

:func:`rewrite` changes only the lines of what is changed, as somebody at an editor would do: the
comments, the order of the keys, the quotes and the indentation of all the rest stay (ADR-0055).
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import re
from collections.abc import Callable, Mapping
from difflib import SequenceMatcher
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError
from ruamel.yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from ruamel.yaml.scalarstring import (
    DoubleQuotedScalarString,
    FoldedScalarString,
    LiteralScalarString,
    SingleQuotedScalarString,
)

from .errors import UsageError

ORDER = (
    "maruvan",
    "kind",
    "id",
    "name",
    "title",
    "description",
    "tags",
    "language",
    "collection",
    "operator",
    "rights",
    "notes",
    "target",
    "strategy",
    "network",
    "credentials",
    "limits",
    "schedule",
    "notify",
    "keep",
    "export",
    "llm",
)
"""The sections of a project file, in the order of the documentation."""
_STYLES = {
    "'": SingleQuotedScalarString,
    '"': DoubleQuotedScalarString,
    "|": LiteralScalarString,
    ">": FoldedScalarString,
}


def rewrite(text: str, change: Callable[[Any], None]) -> str:
    """The text of a project file after ``change`` to its document, which gets it as plain
    dictionaries and lists: YAML with everything else as it was, or JSON.

    ``UsageError`` for a file that is written so that this cannot be done without a loss."""
    if text.lstrip().startswith("{"):
        document = json.loads(text)
        change(document)
        return json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    document = _load(text)
    wanted = copy.deepcopy(document)
    change(wanted)
    if _same(document, wanted):
        return text
    try:
        edited = _Edit(text if text.endswith("\n") else text + "\n").to(document, wanted)
        if _same(_load(edited), wanted):
            return edited
    except (_TooHard, YAMLError, ValueError, IndexError):
        pass  # what came out is no YAML, or means something else
    with contextlib.suppress(YAMLError, ValueError):
        edited = _written_anew(text, wanted)
        if _same(_load(edited), wanted):
            return edited
    raise UsageError("this project file cannot be changed piece by piece: edit its text")


def put_section(document: Any, name: str, wanted: Mapping[str, Any] | None) -> None:
    """Give a document another section ``name``, or none. Fields of extensions (``x-…``) stay."""
    if wanted is None:
        document.pop(name, None)
        return
    current = document.get(name)
    if not isinstance(current, dict):
        current = document[name] = {}
    for key in [key for key in current if key not in wanted and not key.startswith("x-")]:
        del current[key]
    for key, value in wanted.items():
        if current.get(key) != value:
            current[key] = value


def need_format(document: Any, version: str) -> None:
    """Raise the version of the format to the one that a new field needs."""
    now = str(document.get("maruvan"))
    if re.fullmatch(r"[0-9]+\.[0-9]+", now) and _version(now) < _version(version):
        document["maruvan"] = version


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


# --- the text -----------------------------------------------------------------------------


class _TooHard(Exception):
    """This text is not written the way that :class:`_Edit` can change."""


class _Edit:
    """The changes of a text, found by comparing its document with the wanted one."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.root = YAML(typ="safe", pure=True).compose(text)
        self.parts: list[tuple[int, int, str]] = []
        self.step, self.dash = _indentation(self.root)

    def to(self, document: Any, wanted: Any) -> str:
        if not isinstance(self.root, MappingNode) or self.root.flow_style or not wanted:
            raise _TooHard
        self._mapping(self.root, document, wanted, top=True)
        result, done = [], 0
        for start, end, new in sorted(self.parts, key=lambda part: part[:2]):
            if start < done:
                raise _TooHard
            result += [self.text[done:start], new]
            done = end
        return "".join(result) + self.text[done:]

    def _mapping(
        self, node: MappingNode, old: Mapping[str, Any], new: Mapping[str, Any], top: bool = False
    ) -> None:
        entries = {key.value: (key, value) for key, value in node.value}
        if set(entries) != set(old) or node.flow_style:
            raise _TooHard
        for name, (key, value) in entries.items():
            if name not in new:
                self._cut(key.start_mark.index, self._end(key, value))
            elif not _same(old[name], new[name]):
                self._value(key, value, old[name], new[name])
        names = list(entries)
        column = node.value[0][0].start_mark.column
        added = [name for name in new if name not in old]
        if top:
            added.sort(key=lambda name: ORDER.index(name) if name in ORDER else len(ORDER))
        for name in added:
            after = names[-1]
            if top and name in ORDER:
                before = [one for one in names if one in ORDER[: ORDER.index(name)]]
                after = max(before, key=ORDER.index) if before else after
            self._insert(self._end(*entries[after]), self._dump({name: _styled(new[name])}), column)
            # the next new one of this mapping comes after it
            entries[name] = entries[after]
            names.insert(names.index(after) + 1, name)

    def _value(self, key: Node, value: Node, old: Any, new: Any) -> None:
        colon = self.text.index(":", key.end_mark.index) + 1
        start, end = value.start_mark.index, self._end(key, value)
        column = key.start_mark.column
        block = isinstance(value, MappingNode | SequenceNode) and not value.flow_style
        if isinstance(value, MappingNode) and block and isinstance(new, Mapping) and new:
            self._mapping(value, old, new)
        elif isinstance(value, SequenceNode) and block and isinstance(new, list) and new:
            self._items(value, old, new)
        elif isinstance(value, MappingNode | SequenceNode) and not block:
            document = YAML(typ="rt")
            document.preserve_quotes = True
            now = document.load(self.text[start : value.end_mark.index])
            if isinstance(now, dict) and isinstance(new, Mapping):
                _merge(now, new)
            elif isinstance(now, list) and isinstance(new, list):
                # an item that was there keeps its quotes
                now = [next((one for one in now if _same(one, item)), item) for item in new]
            else:
                now = new
            self.parts.append((start, value.end_mark.index, self._flow(now)))
        elif isinstance(value, ScalarNode) and start < end and not isinstance(new, Mapping | list):
            written = _indented(self._dump({"k": _styled(new, value.style)})[3:], column)
            head, *body = written.split("\n", 1)
            line = self._line_end(end)
            if body:  # the comment behind the value goes behind the mark of the block
                self.parts.append((start, line, head + self.text[end:line] + "\n" + body[0]))
            else:
                self.parts.append((start, end, head))
        else:
            head, *body = _indented(self._dump({"k": new})[2:], column).split("\n", 1)
            if block:  # the comment behind the key is not one of what goes
                head += self.text[colon : self._line_end(colon)]
                end = self._line_end(end)
            self.parts.append((colon, end, "\n".join([head, *body])))

    def _items(self, node: SequenceNode, old: list[Any], new: list[Any]) -> None:
        """Take items out of a list and put others in; the rest keeps its comments."""
        items = [(item.start_mark.index, self._end(item, item)) for item in node.value]
        column = node.start_mark.column
        before, after = ([json.dumps(one, default=str) for one in part] for part in (old, new))
        for what, i1, i2, j1, j2 in SequenceMatcher(None, before, after, False).get_opcodes():
            if what == "equal":
                continue
            for start, end in items[i1:i2]:
                self._cut(start, end)
            for item in new[j1:j2]:
                dumped = self._dump({"k": [item]}).split("\n", 1)[1]
                dumped = "\n".join(line[self.dash :] for line in dumped.split("\n"))
                if i1 == 0:
                    first = self._line(items[0][0])
                    self.parts.append((first, first, _indented(f"\n{dumped}", column)[1:] + "\n"))
                else:
                    self._insert(items[i1 - 1][1], dumped, column)

    # --- places -----------------------------------------------------------------------------

    def _line(self, index: int) -> int:
        """Where the line of a place begins."""
        return self.text.rfind("\n", 0, index) + 1

    def _line_end(self, index: int) -> int:
        return self.text.index("\n", index)

    def _end(self, key: Node, value: Node) -> int:
        """Where the content of an entry ends: the marks of a block go on over the comments that
        come after it."""
        if isinstance(value, MappingNode | SequenceNode) and not value.flow_style and value.value:
            last = value.value[-1]
            return self._end(*last) if isinstance(last, tuple) else self._end(last, last)
        start, end = value.start_mark.index, value.end_mark.index
        if start == end:  # nothing is written
            return self.text.index(":", key.end_mark.index) + 1
        return int(start) + len(self.text[start:end].rstrip())

    def _cut(self, start: int, end: int) -> None:
        """Take out whole lines."""
        first = self._line(start)
        if self.text[first:start].strip(" -"):
            raise _TooHard
        self.parts.append((first, self._line_end(end) + 1, ""))

    def _insert(self, after: int, lines: str, column: int) -> None:
        """Put lines below the line of a place."""
        place = self._line_end(after) + 1
        self.parts.append((place, place, _indented(f"\n{lines}", column)[1:] + "\n"))

    # --- values -----------------------------------------------------------------------------

    def _dump(self, document: Any) -> str:
        yaml = YAML(typ="rt")
        yaml.width = 4096
        yaml.indent(mapping=self.step, sequence=self.dash + 2, offset=self.dash)
        buffer = io.StringIO()
        yaml.dump(document, buffer)
        return buffer.getvalue().removesuffix("...\n").rstrip("\n")

    def _flow(self, value: Any) -> str:
        """A list or a mapping in one line."""
        if isinstance(value, Mapping) and not isinstance(value, CommentedMap):
            value = CommentedMap(value)
        elif isinstance(value, list) and not isinstance(value, CommentedSeq):
            value = CommentedSeq(value)
        if isinstance(value, CommentedMap | CommentedSeq):
            value.fa.set_flow_style()
        return self._dump({"k": value})[3:]


def _styled(value: Any, style: str | None = None) -> Any:
    """A text of more than one line as a block, another one in the quotes of the one before."""
    if type(value) is not str:
        return value
    if "\n" not in value:
        return _STYLES.get(style or "", str)(value)
    plain = all(line == line.strip() for line in value.split("\n")) and value[0] != "\n"
    if not plain or value.endswith("\n\n"):
        return value  # in quotes, where all of it is to be seen
    return FoldedScalarString(value) if style == ">" else LiteralScalarString(value)


def _indentation(root: Any) -> tuple[int, int]:
    """How far this file moves the keys of a section, and the dashes of a list, to the right."""
    steps: list[int] = []
    dashes: list[int] = []
    nodes = [root]
    while nodes:
        node = nodes.pop()
        if isinstance(node, SequenceNode):
            nodes += node.value
        if not isinstance(node, MappingNode) or node.flow_style:
            continue
        for key, value in node.value:
            nodes.append(value)
            if not isinstance(value, MappingNode | SequenceNode) or value.flow_style:
                continue
            moved = value.start_mark.column - key.start_mark.column
            (steps if isinstance(value, MappingNode) else dashes).append(moved)
    return min(steps, default=2) or 2, min(dashes, default=2)


def _indented(lines: str, column: int) -> str:
    """Move all lines but the first to the right."""
    first, *rest = lines.split("\n")
    return "\n".join([first, *(" " * column + line if line else line for line in rest)])


def _written_anew(text: str, wanted: Any) -> str:
    """The whole file written by the library, for a text that :class:`_Edit` cannot change."""
    yaml = YAML(typ="rt")
    yaml.width = 4096
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    document = yaml.load(text)
    _merge(document, wanted)
    buffer = io.StringIO()
    yaml.dump(document, buffer)
    return buffer.getvalue()


def _merge(document: Any, wanted: Mapping[str, Any]) -> None:
    """Make a document of the library equal to ``wanted``; what is the same stays."""
    for key in [key for key in document if key not in wanted]:
        del document[key]
    for key, value in wanted.items():
        now = document.get(key)
        if key in document and _same(now, value):
            continue
        if isinstance(now, dict) and isinstance(value, Mapping):
            _merge(now, value)
        else:
            document[key] = value


def _load(text: str) -> Any:
    return YAML(typ="safe", pure=True).load(text)


def _same(one: Any, other: Any) -> bool:
    """Whether two values are written the same: ``1`` is not ``true``."""
    if isinstance(one, Mapping) and isinstance(other, Mapping):
        return one.keys() == other.keys() and all(_same(one[key], other[key]) for key in one)
    if isinstance(one, list) and isinstance(other, list):
        return len(one) == len(other) and all(map(_same, one, other))
    return bool(one == other) and isinstance(one, bool) == isinstance(other, bool)
