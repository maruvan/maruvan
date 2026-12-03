"""Sources of ``import.mail``: mbox, EML, Apple Mail EMLX, Maildir and PST, or folders of them.

A file is recognized by its content, not its name: mbox starts with a ``From `` line, a
message with mail headers, PST with ``!BDN``; gzip is opened transparently (Pipermail
archives are ``*.txt.gz``). Folder names of the mail come from the paths: Thunderbird keeps
subfolders in ``<name>.sbd/``, Maildir++ names them ``.Parent.Child``.
"""

from __future__ import annotations

import gzip
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal, cast

Kind = Literal["mbox", "eml", "emlx", "pst"]

GZIP_MAGIC = b"\x1f\x8b"
PST_MAGIC = b"!BDN"
BOM = b"\xef\xbb\xbf"
SNIFF_BYTES = 8192
LINE_CHUNK = 1 << 20
_HEADER_LINE = re.compile(rb"^[\x21-\x39\x3b-\x7e]+:[ \t]?")
_KNOWN_HEADER = re.compile(
    rb"^(from|date|subject|message-id|received|return-path|delivered-to|mime-version|to)"
    rb"[ \t]*:",
    re.IGNORECASE | re.MULTILINE,
)
_EMLX_LENGTH = re.compile(rb"^(\d+)[ \t]*\r?\n")
MAILDIR_FLAGS = {
    "D": "draft",
    "F": "flagged",
    "P": "passed",
    "R": "replied",
    "S": "seen",
    "T": "trashed",
}
MAILBOX_SUFFIXES = (".mbox", ".mbx", ".txt")


@dataclass(frozen=True)
class Source:
    kind: Kind
    path: Path
    rel: str
    """Path inside the import, POSIX; the file name for a single file."""
    folder: str
    """Mail folder of its messages; empty for the top level."""
    compressed: bool = False
    flags: tuple[str, ...] = ()


@dataclass
class Scan:
    sources: list[Source] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    """``(rel, reason)`` of files that are not mail or cannot be read."""


def sniff(path: Path) -> tuple[Kind | None, bool]:
    """Kind of a file by its first bytes, and whether it is gzip-compressed."""
    with path.open("rb") as fh:
        head = fh.read(SNIFF_BYTES)
    compressed = head.startswith(GZIP_MAGIC)
    if compressed:
        try:
            with gzip.open(path, "rb") as fh:
                head = fh.read(SNIFF_BYTES)
        except (OSError, EOFError):
            return None, True
    elif head.startswith(PST_MAGIC):
        return "pst", False
    elif path.name.lower().endswith(".emlx") and _EMLX_LENGTH.match(head):
        return "emlx", False
    text = head.removeprefix(BOM).lstrip(b"\r\n")
    if text.startswith(b"From "):
        return "mbox", compressed
    if _HEADER_LINE.match(text) and _KNOWN_HEADER.search(text):
        return "eml", compressed
    return None, compressed


def scan(root: Path) -> Scan:
    """Mail sources under ``root``: a single file or a folder walked in name order."""
    if root.is_file():
        kind, compressed = sniff(root)
        if kind is None:
            raise ValueError(
                f"{root.name} is not an mbox, EML, EMLX or PST file; give the file or a folder "
                "with mail"
            )
        folder = mailbox_name(root.name) if kind in ("mbox", "pst") else ""
        return Scan([Source(kind, root, root.name, folder, compressed)])
    if not root.is_dir():
        raise ValueError(f"{root} is neither a file nor a folder")
    result = Scan()
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        rel_dir = here.relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames.sort()
        for name in list(dirnames):
            if (here / name).is_symlink():
                dirnames.remove(name)
                result.skipped.append((_join(rel_dir, name), "link"))
        if is_maildir(here):
            folder = folder_name(rel_dir)
            for sub in ("cur", "new"):
                for message in sorted((here / sub).iterdir()):
                    rel = _join(rel_dir, f"{sub}/{message.name}")
                    if message.is_symlink() or not message.is_file():
                        result.skipped.append((rel, "link" if message.is_symlink() else "folder"))
                        continue
                    flags = maildir_flags(message.name)
                    result.sources.append(Source("eml", message, rel, folder, flags=flags))
            dirnames[:] = [d for d in dirnames if d not in ("cur", "new", "tmp")]
        for name in sorted(filenames):
            path = here / name
            rel = _join(rel_dir, name)
            if path.is_symlink():
                result.skipped.append((rel, "link"))
                continue
            try:
                kind, compressed = sniff(path)
            except OSError:
                result.skipped.append((rel, "unreadable"))
                continue
            if kind is None:
                result.skipped.append((rel, "not_mail"))
                continue
            if kind in ("mbox", "pst"):
                folder = folder_name(_join(rel_dir, mailbox_name(name)))
            else:
                folder = folder_name(rel_dir)
            result.sources.append(Source(kind, path, rel, folder, compressed))
    return result


def is_maildir(path: Path) -> bool:
    return (path / "cur").is_dir() and (path / "new").is_dir()


def maildir_flags(name: str) -> tuple[str, ...]:
    """Flags in the info part of a Maildir file name: ``<unique>:2,RS`` (``!`` on Windows)."""
    for separator in (":2,", "!2,"):
        if separator in name:
            letters = name.rsplit(separator, 1)[1]
            return tuple(MAILDIR_FLAGS[c] for c in sorted(set(letters)) if c in MAILDIR_FLAGS)
    return ()


def mailbox_name(filename: str) -> str:
    """Folder name of an mbox or PST file: ``2024-May.txt.gz`` is ``2024-May``."""
    name = filename
    if name.lower().endswith(".gz"):
        name = name[:-3]
    lowered = name.lower()
    for suffix in (*MAILBOX_SUFFIXES, ".pst", ".ost"):
        if lowered.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def folder_name(rel: str) -> str:
    """Mail folder of a path: ``Inbox.sbd/Work`` and ``.Inbox.Work`` are ``Inbox/Work``."""
    parts: list[str] = []
    for segment in rel.split("/"):
        if not segment or segment == ".":
            continue
        if segment.startswith(".") and len(segment) > 1:  # Maildir++ subfolder
            parts.extend(s for s in segment[1:].split(".") if s)
            continue
        lowered = segment.lower()
        for suffix in (".sbd", ".mbox"):
            if lowered.endswith(suffix) and len(segment) > len(suffix):
                segment = segment[: -len(suffix)]
                break
        parts.append(segment)
    return "/".join(parts)


def open_source(source: Source) -> IO[bytes]:
    if source.compressed:
        return cast(IO[bytes], gzip.open(source.path, "rb"))
    return source.path.open("rb")


def emlx_span(head: bytes) -> tuple[int, int] | None:
    """Offset and length of the message in an Apple Mail ``.emlx`` file."""
    match = _EMLX_LENGTH.match(head)
    if match is None:
        return None
    return match.end(), int(match.group(1))


class MboxReader:
    """Splits an mbox stream into messages without loading it (RFC 4155).

    A line that starts with ``From `` begins a message, as in :mod:`mailbox`. The empty line
    before it separates messages and is not part of the message. ``>From`` quoting is kept as
    it is: the original mbox stays in the package.
    """

    def __init__(self, stream: IO[bytes], offset: int = 0) -> None:
        self.stream = stream
        if offset:
            stream.seek(offset)
        self.pos = offset
        self._line_start = True
        self._from: tuple[int, bytes] | None = None
        while True:
            start = self.pos
            line = self._readline()
            if not line:
                break
            if line.removeprefix(BOM).startswith(b"From "):
                self._from = (start, line)
                break

    @property
    def next_offset(self) -> int | None:
        """Offset of the next message, or ``None`` at the end."""
        return None if self._from is None else self._from[0]

    def read(self, write: Callable[[bytes], object]) -> tuple[int, bytes] | None:
        """Pass the next message to ``write``; return its offset and ``From `` line."""
        if self._from is None:
            return None
        start, envelope = self._from
        self._from = None
        held = b""
        while True:
            at_start = self._line_start
            offset = self.pos
            line = self._readline()
            if not line:
                break
            if at_start and line.startswith(b"From "):
                self._from = (offset, line)
                break
            if held:
                write(held)
                held = b""
            if at_start and line in (b"\n", b"\r\n"):
                held = line
            else:
                write(line)
        return start, envelope

    def _readline(self) -> bytes:
        line = self.stream.readline(LINE_CHUNK)
        self.pos += len(line)
        self._line_start = line.endswith(b"\n")
        return line


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


__all__ = [
    "Kind",
    "MboxReader",
    "Scan",
    "Source",
    "emlx_span",
    "folder_name",
    "mailbox_name",
    "maildir_flags",
    "open_source",
    "scan",
    "sniff",
]
