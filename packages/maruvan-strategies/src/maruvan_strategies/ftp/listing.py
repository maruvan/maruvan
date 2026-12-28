"""Directory listings of FTP servers: ``MLSD`` (RFC 3659) and ``LIST`` in Unix and DOS forms.

``MLSD`` is machine-readable: type, size and modification time in UTC. ``LIST`` is whatever
the server's ``ls`` prints; its dates are local to the server and often lack the year or the
time, so they are kept as listed and never turned into timestamps.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

EntryKind = Literal["file", "dir", "link", "other"]

_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_UNIX = re.compile(
    r"^(?P<type>[-dlbcpsD])(?P<mode>[-rwxsStTlL]{9})\S*\s+"
    r"(?P<owner>.+?)\s+(?P<size>\d+)\s+"
    rf"(?P<date>(?:{_MONTHS})\s+\d{{1,2}}\s+(?:\d{{1,2}}:\d{{2}}|\d{{4}})"
    r"|\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})"
    r" (?P<name>.+)$",
    re.IGNORECASE,
)
_DOS = re.compile(
    r"^(?P<date>\d{2}-\d{2}-\d{2,4})\s+(?P<time>\d{1,2}:\d{2}(?:\s*[AP]M)?)\s+"
    r"(?P<size><DIR>|\d+)\s+(?P<name>.+)$",
    re.IGNORECASE,
)
_MLSD_TIME = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\.\d+)?$")


@dataclass(frozen=True)
class Entry:
    """One line of a listing."""

    name: str
    kind: EntryKind
    size: int | None = None
    modified: str | None = None
    """Modification time in UTC (ISO 8601), only when the server states it exactly (MLSD)."""
    listed_date: str | None = None
    """The date as ``LIST`` shows it: server-local, sometimes without the year."""
    unique: str | None = None
    """The ``unique`` fact of MLSD: the same folder reached by two paths has the same value."""
    target: str | None = None
    """Where a symbolic link points."""
    mode: str | None = None
    """Unix permissions as listed, such as ``rwxr-xr-x`` or ``0755``."""


def _lines(text: str) -> list[str]:
    """The lines of a reply. ``str.splitlines`` would also break a name at U+2028 or U+0085."""
    return re.split(r"\r\n|\r|\n", text)


def parse_mlsd(text: str) -> tuple[list[Entry], list[str]]:
    """Entries of an ``MLSD`` reply and the lines that could not be read."""
    entries: list[Entry] = []
    unparsed: list[str] = []
    for line in _lines(text):
        if not line.strip():
            continue
        facts_text, sep, name = line.partition(" ")
        if not sep or "=" not in facts_text or not name:
            unparsed.append(line)
            continue
        facts: dict[str, str] = {}
        for fact in facts_text.split(";"):
            key, eq, value = fact.partition("=")
            if eq:
                facts[key.strip().lower()] = value
        kind_text = facts.get("type", "")
        kind_lower = kind_text.lower()
        if kind_lower in ("cdir", "pdir") or name in (".", ".."):
            continue
        target = None
        kind: EntryKind
        if kind_lower == "file":
            kind = "file"
        elif kind_lower == "dir":
            kind = "dir"
        elif kind_lower.startswith(("os.unix=slink", "os.unix=symlink")):
            kind = "link"
            target = kind_text.partition(":")[2] or None
        else:
            kind = "other"
        size_text = facts.get("size", "")
        entries.append(
            Entry(
                name=name,
                kind=kind,
                size=int(size_text) if size_text.isdigit() else None,
                modified=mlsd_time(facts.get("modify")),
                unique=facts.get("unique") or None,
                target=target,
                mode=facts.get("unix.mode") or None,
            )
        )
    return entries, unparsed


def mlsd_folder_unique(text: str) -> str | None:
    """The ``unique`` fact of the listed folder itself (its ``type=cdir`` line)."""
    for line in _lines(text):
        facts_text = line.partition(" ")[0].lower()
        facts = dict(fact.partition("=")[::2] for fact in facts_text.split(";") if "=" in fact)
        if facts.get("type") == "cdir":
            return facts.get("unique") or None
    return None


def parse_list(text: str) -> tuple[list[Entry], list[str]]:
    """Entries of a ``LIST`` reply in Unix or DOS form and the lines that could not be read."""
    entries: list[Entry] = []
    unparsed: list[str] = []
    for line in _lines(text):
        if not line.strip() or line.lower().startswith("total "):
            continue
        entry = _unix_entry(line) or _dos_entry(line)
        if entry is None:
            unparsed.append(line)
        elif entry.name not in (".", ".."):
            entries.append(entry)
    return entries, unparsed


def parse_listing(text: str, mlsd: bool) -> tuple[list[Entry], list[str]]:
    """Entries of an ``MLSD`` or a ``LIST`` reply and the lines that could not be read."""
    return parse_mlsd(text) if mlsd else parse_list(text)


def _unix_entry(line: str) -> Entry | None:
    match = _UNIX.match(line)
    if match is None:
        return None
    type_char = match.group("type")
    name = match.group("name")
    target = None
    kind: EntryKind
    if type_char == "-":
        kind = "file"
    elif type_char in "dD":
        kind = "dir"
    elif type_char == "l":
        kind = "link"
        name, arrow, link_target = name.partition(" -> ")
        target = link_target if arrow else None
    else:
        kind = "other"
    return Entry(
        name=name,
        kind=kind,
        size=int(match.group("size")) if kind == "file" else None,
        listed_date=" ".join(match.group("date").split()),
        target=target,
        mode=match.group("mode"),
    )


def _dos_entry(line: str) -> Entry | None:
    match = _DOS.match(line)
    if match is None:
        return None
    size = match.group("size")
    is_dir = size.upper() == "<DIR>"
    return Entry(
        name=match.group("name"),
        kind="dir" if is_dir else "file",
        size=None if is_dir else int(size),
        listed_date=f"{match.group('date')} {match.group('time')}",
    )


def mlsd_time(value: str | None) -> str | None:
    """``YYYYMMDDHHMMSS[.sss]`` of MLSD and MDTM (always UTC) as ISO 8601."""
    match = _MLSD_TIME.match(value or "")
    if match is None:
        return None
    year, month, day, hour, minute, second = match.groups()
    return f"{year}-{month}-{day}T{hour}:{minute}:{second}Z"


__all__ = [
    "Entry",
    "EntryKind",
    "mlsd_folder_unique",
    "mlsd_time",
    "parse_list",
    "parse_listing",
    "parse_mlsd",
]
