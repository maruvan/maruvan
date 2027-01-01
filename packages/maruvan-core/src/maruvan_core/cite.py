"""Citation lines of captures (FR-CLI-10): plain text, BibTeX and CSL-JSON.

A citation names what was archived and lets a reader check that the package they get is
the one cited: the source address, the date of the capture, the capture id and the
SHA-256 of its manifest ``maruvan.json``. Everything comes from the manifest, so URL
secrets are already masked there (FR-REC-02).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import UsageError
from .export import MANIFEST, capture_dirs
from .project import ProjectFileError, load_project
from .storage import Storage

CITE_FORMATS = ("text", "bibtex", "csl-json")

_BIBTEX_SPECIAL = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


@dataclass(frozen=True)
class Citation:
    """What a citation of one capture says."""

    capture_id: str
    project: str | None
    """The name of the project."""
    title: str
    url: str | None
    captured_at: str
    """When the capture started, ISO 8601 as in the manifest."""
    manifest_sha256: str
    software: str
    operator: str | None
    status: str
    path: Path
    recorded: tuple[str, str] | None = None
    """When another program made the first and the last record of an imported web archive
    (ADR-0059): the resource looked so then, and not when it was imported."""

    @property
    def when(self) -> str:
        """``2026-11-27 10:00 UTC``."""
        moment = _parse_time(self.captured_at)
        return moment.strftime("%Y-%m-%d %H:%M UTC")

    @property
    def date(self) -> dt.date:
        """The day when the resource was seen."""
        return _parse_time(self.recorded[1] if self.recorded else self.captured_at).date()

    def archived(self) -> str:
        """``Archived by OPERATOR on DATE with Maruvan VERSION (partial capture)``; an imported
        web archive was ``Recorded`` before, by another program."""
        by = f" by {_no_end_dot(self.operator)}" if self.operator else ""
        line = f"Archived{by} on {self.when} with {self.software}"
        if self.recorded:
            first, last = (_parse_time(one).date().isoformat() for one in self.recorded)
            days = first if first == last else f"{first} to {last}"
            line = f"Recorded {days}, imported{by} on {self.when} with {self.software}"
        if self.status != "complete":
            line += f" ({self.status} capture)"
        return line

    def checksum(self) -> str:
        return f"Capture {self.capture_id}, {MANIFEST} sha256 {self.manifest_sha256}"


def citation(capture: Path) -> Citation:
    """The citation of a finished capture folder (one with ``maruvan.json``)."""
    manifest_path = capture / MANIFEST
    try:
        data = manifest_path.read_bytes()
    except FileNotFoundError:
        raise UsageError(f"{capture} has no {MANIFEST}: only finished captures are cited") from None
    manifest: dict[str, Any] = json.loads(data)
    project = manifest.get("project") or {}
    version = next(
        (
            str(item.get("version"))
            for item in manifest.get("software") or ()
            if str(item.get("name", "")).lower() == "maruvan"
        ),
        None,
    )
    operator = (manifest.get("operator") or {}).get("label")
    return Citation(
        capture_id=str(manifest["capture_id"]),
        project=str(project["name"]) if project.get("name") else None,
        title=str(project.get("title") or project.get("name") or manifest["capture_id"]),
        # the files of a local import have a path, which is no address
        url=None
        if project.get("input_path")
        else project.get("canonical_url") or project.get("input_url") or None,
        captured_at=str(manifest["started_at"]),
        manifest_sha256=hashlib.sha256(data).hexdigest(),
        software=f"Maruvan {version}" if version else "Maruvan",
        operator=str(operator) if operator else None,
        status=str(manifest.get("status") or "complete"),
        path=capture,
        recorded=_recorded(manifest),
    )


def _recorded(manifest: dict[str, Any]) -> tuple[str, str] | None:
    """``coverage.recorded`` of an imported web archive, when it has two dates."""
    period = (manifest.get("coverage") or {}).get("recorded")
    if not isinstance(period, dict):
        return None
    try:
        first, last = str(period["from"]), str(period["to"])
        _parse_time(first), _parse_time(last)
    except (KeyError, ValueError):
        return None
    return first, last


def cite_collection(
    storage: Storage, collection: str
) -> tuple[list[Citation], list[dict[str, Any]]]:
    """The latest finished capture of every project of a collection, by the name of the
    project, and the projects that have none yet, as ``project`` and ``url`` (FR-AGT-09)."""
    folder = storage.root / "collections" / collection / "projects"
    projects = sorted(path.parent for path in folder.glob("*/project.yaml"))
    if not projects:
        raise UsageError(f"no projects in the collection {collection!r} of {storage.root}")
    items: list[Citation] = []
    missing: list[dict[str, Any]] = []
    for project in projects:
        captures = capture_dirs(project)
        if captures:
            items.append(citation(captures[-1]))
            continue
        try:
            url = (load_project(project / "project.yaml").data.get("target") or {}).get("url")
        except ProjectFileError:
            url = None  # edited by hand and broken: its name says enough
        missing.append({"project": project.name, "url": url})
    return items, missing


def as_text(item: Citation) -> str:
    """One line: title, address, who archived it and when, the capture and its checksum."""
    parts = [item.title, *([item.url] if item.url else []), item.archived(), item.checksum()]
    return ". ".join(_no_end_dot(part) for part in parts) + "."


def as_bibtex(item: Citation) -> str:
    """A ``@misc`` entry keyed by the capture id; ``url`` and ``urldate`` for biblatex."""
    fields = [("title", "{" + _bibtex(item.title) + "}")]
    if item.url:
        fields += [
            ("howpublished", r"\url{" + _url_in_tex(item.url) + "}"),
            ("url", _url_in_tex(item.url, escape=False)),
        ]
    fields += [
        ("urldate", item.date.isoformat()),
        ("year", str(item.date.year)),
        ("note", _bibtex(f"{item.archived()}. {item.checksum()}")),
    ]
    body = "".join(f"  {name} = {{{value}}},\n" for name, value in fields)
    return f"@misc{{{item.capture_id},\n{body}}}"


def as_csl(item: Citation) -> dict[str, Any]:
    """A CSL-JSON item: ``accessed`` is the day when the resource was seen,
    ``archive_location`` the capture."""
    result: dict[str, Any] = {
        "id": item.capture_id,
        "type": "webpage" if item.url else "document",
        "title": item.title,
    }
    if item.url:
        result["URL"] = item.url
    date = item.date
    result["accessed"] = {"date-parts": [[date.year, date.month, date.day]]}
    if item.operator:
        result["archive"] = item.operator
    result["archive_location"] = item.capture_id
    result["note"] = f"{item.archived()}. {item.checksum()}"
    return result


def render(items: list[Citation], fmt: str) -> str:
    """Several citations in one format: lines, BibTeX entries, or one CSL-JSON array."""
    if fmt == "text":
        return "\n".join(as_text(item) for item in items)
    if fmt == "bibtex":
        return "\n\n".join(as_bibtex(item) for item in items)
    if fmt == "csl-json":
        return json.dumps([as_csl(item) for item in items], ensure_ascii=False, indent=2)
    raise UsageError(f"unknown citation format {fmt!r}: use {', '.join(CITE_FORMATS)}")


def _parse_time(value: str) -> dt.datetime:
    moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.UTC)
    return moment.astimezone(dt.UTC)


def _no_end_dot(text: str) -> str:
    return text.strip().rstrip(".")


def _bibtex(text: str) -> str:
    return "".join(_BIBTEX_SPECIAL.get(char, char) for char in text)


def _url_in_tex(url: str, *, escape: bool = True) -> str:
    """Braces would end the field, so they are percent-encoded; ``\\url`` needs ``%`` and
    ``#`` escaped, the verbatim ``url`` field of biblatex does not."""
    safe = url.replace("{", "%7B").replace("}", "%7D").replace("\\", "%5C")
    return re.sub(r"([%#])", r"\\\1", safe) if escape else safe
