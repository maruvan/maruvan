"""Static HTML view of a capture (FR-EXP-05, spec sections 10 and 12.1).

A folder, or a ZIP with one top-level folder, with ``index.html`` that opens in any browser
without Maruvan. Pages are built from the normalized entities: feeds (messages, posts,
comments), pages (wikis, CMS, web pages), a table of files and a table of the other
entities (channels, folders, accounts). ``content_html`` is shown as stored, since it is
sanitized when entities are built (FR-ENT-04); media and files are linked to their copies
under ``data/``, with the same paths as in the package (FR-ENT-05).

The view needs no network and runs no code: no scripts, fonts or styles from anywhere, and a
Content-Security-Policy that forbids scripts and requests to other hosts on top of that.
URLs and ``extra`` pass through the secret masking of the recorder (FR-REC-02).

Entities go through a temporary SQLite file next to the output, so a mailbox with a
million messages does not have to fit in memory.

:class:`LiveView` makes the same pages one by one, when ``maruvan view`` asks for them.
"""

from __future__ import annotations

import html
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import quote, unquote

from . import __version__
from .checked import CHECKED
from .errors import UsageError
from .events import utc_now
from .export import (
    MANIFEST,
    _atomic,
    has_entities,
    personal_data_reasons,
    personal_data_warnings,
    stored_project,
)
from .languages import Language
from .view_texts import local_time, translate
from .warc import mask_url, mask_urls, mask_urls_in_text

VIEW_MARKER = "maruvan-view.json"
VIEW_VERSION = "1.0"
PAGE_SIZE = 100
"""Items of a feed or of a list of pages on one HTML page."""
TABLE_PAGE_SIZE = 500
"""Rows of the files table and of the table of other entities on one HTML page."""

CONTENT_KINDS = ("post", "message", "comment", "video", "page")
FILE_KINDS = ("file", "media")
WARNINGS = {
    "credentials": "this capture was made with credentials and may contain personal data of "
    "other people (FR-EXP-08); check before sharing",
    "import": "this capture is an import of a personal archive and contains personal data of "
    "other people (FR-EXP-08); check before sharing",
}
"""Those of ``personal_data_warnings`` without the name of the strategy, for a live view."""
PART_OF_CHAIN = "incremental: what did not change is in the captures before"
UNCHANGED = "not changed since the capture"
AWAY = "not changed since a capture that is not here:"
HEADER_KINDS = ("channel", "account")
SECTIONS = {
    "post": "Posts",
    "message": "Messages",
    "comment": "Comments",
    "video": "Videos",
    "page": "Pages",
    "files": "Files",
    "other": "Other entities",
}
SLUGS = {
    "post": "posts",
    "message": "messages",
    "comment": "comments",
    "video": "videos",
    "page": "pages",
    "files": "files",
    "other": "other",
}
MAX_HEADER_CARDS = 20
EXTERNAL_LINK = re.compile(r'<a (?=[^<>]*href="(?:https?:|mailto:|//))', re.IGNORECASE)
LOCAL_LINK = re.compile(r'((?:src|href|poster)=")(data/[^"<>]*)"')
"""An address of ``content_html`` that leads into the package."""
GENERIC_MIME = ("", "application/octet-stream", "binary/octet-stream")
COMPRESSED_SUFFIXES = frozenset(
    {
        *(".gz", ".zip", ".7z", ".rar", ".bz2", ".xz", ".zst", ".wacz"),
        *(".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".webm", ".mov"),
        *(".mp3", ".ogg", ".m4a", ".opus", ".pdf", ".docx", ".xlsx", ".pptx"),
    }
)

CSP = (
    "default-src 'none'; img-src 'self' file: data:; media-src 'self' file:; "
    "style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'"
)
STYLE = """
:root { color-scheme: light dark; --fg: #1d1d1f; --muted: #6e6e73; --bg: #fff;
  --panel: #f5f5f7; --line: #d9d9de; --accent: #0b57d0; --warn-bg: #fff4ce; --warn: #6b4f00; }
@media (prefers-color-scheme: dark) {
  :root { --fg: #ececf0; --muted: #a1a1aa; --bg: #18181b; --panel: #232327; --line: #3a3a40;
    --accent: #8ab4f8; --warn-bg: #3d3214; --warn: #f5d76e; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main, .bar { max-width: 960px; margin: 0 auto; padding: 0 16px; }
.bar { display: flex; flex-wrap: wrap; gap: 4px 16px; padding-top: 12px; padding-bottom: 12px;
  border-bottom: 1px solid var(--line); }
.bar a { text-decoration: none; }
a { color: var(--accent); }
h1 { font-size: 1.6em; margin: 24px 0 4px; }
h2 { font-size: 1.25em; margin: 24px 0 8px; }
h3 { font-size: 1.05em; margin: 6px 0; }
.muted, .meta { color: var(--muted); }
.meta { font-size: .9em; display: flex; flex-wrap: wrap; gap: 2px 12px; }
.warning { background: var(--warn-bg); color: var(--warn); padding: 10px 14px;
  border-radius: 8px; margin: 16px 0; }
.item { border-bottom: 1px solid var(--line); padding: 14px 0; }
.content { overflow-wrap: anywhere; }
.text { white-space: pre-wrap; }
.content img, .attachments img { max-width: 100%; height: auto; }
.attachments { list-style: none; padding: 0; margin: 8px 0; display: flex; flex-wrap: wrap;
  gap: 8px; }
.attachments img { max-height: 320px; border-radius: 6px; }
.attachments video { max-width: 100%; max-height: 360px; }
.badge { display: inline-block; font-size: .8em; padding: 0 6px; border-radius: 4px;
  background: var(--panel); color: var(--muted); }
details pre { background: var(--panel); padding: 8px; overflow-x: auto; font-size: .85em; }
dl.about { display: grid; grid-template-columns: max-content 1fr; gap: 4px 16px; }
dl.about dt { color: var(--muted); }
dl.about dd { margin: 0; overflow-wrap: anywhere; }
.card { background: var(--panel); border-radius: 8px; padding: 12px 14px; margin: 12px 0; }
.table { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: .9em; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--line);
  vertical-align: top; }
td.num { text-align: right; white-space: nowrap; }
td code, .meta code { font-size: .85em; }
.pages { display: flex; flex-wrap: wrap; gap: 4px 10px; margin: 16px 0; }
.sections li { margin: 4px 0; }
footer { margin: 32px 0; font-size: .85em; }
"""


@dataclass
class ViewResult:
    path: Path
    entities: int
    pages: int
    files: int


@dataclass
class _Section:
    key: str
    count: int
    pages: int

    def page_name(self, page: int) -> str:
        return f"{SLUGS[self.key]}-{page}.html"


class _Sink(Protocol):
    def write_text(self, relpath: str, text: str) -> None: ...

    def copy(self, relpath: str, source: Path) -> None: ...


class _DirSink:
    def __init__(self, root: Path) -> None:
        self.root = root

    def write_text(self, relpath: str, text: str) -> None:
        target = self.root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def copy(self, relpath: str, source: Path) -> None:
        target = self.root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        # contents only: the package keeps its files read-only (FR-STO-05), the view does not
        shutil.copyfile(source, target)


class _ZipSink:
    def __init__(self, archive: zipfile.ZipFile, prefix: str) -> None:
        self.archive = archive
        self.prefix = prefix

    def write_text(self, relpath: str, text: str) -> None:
        self.archive.writestr(
            f"{self.prefix}/{relpath}", text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED
        )

    def copy(self, relpath: str, source: Path) -> None:
        compressed = PurePosixPath(relpath).suffix.lower() in COMPRESSED_SUFFIXES
        method = zipfile.ZIP_STORED if compressed else zipfile.ZIP_DEFLATED
        self.archive.write(source, f"{self.prefix}/{relpath}", compress_type=method)


def export_view(
    capture: Path,
    output: Path,
    *,
    files: bool = True,
    page_size: int = PAGE_SIZE,
    table_page_size: int = TABLE_PAGE_SIZE,
) -> ViewResult:
    """Write the static HTML view of ``capture`` to a folder, or to a ZIP if ``output`` ends
    with ``.zip``. ``files`` copies media and files the entities point to into the view.

    An existing folder is replaced only if it is an earlier view (it has ``maruvan-view.json``).
    """
    if output.suffix.lower() == ".zip":
        output.parent.mkdir(parents=True, exist_ok=True)
        with (
            _atomic(output) as tmp,
            zipfile.ZipFile(tmp, "w") as archive,
            _View(capture, output.parent, files, page_size, table_page_size) as view,
        ):
            view.write(_ZipSink(archive, output.stem))
        return view.result(output)

    if output.exists() and (
        not output.is_dir() or (any(output.iterdir()) and not (output / VIEW_MARKER).is_file())
    ):
        raise UsageError(f"{output} exists and is not a Maruvan view: choose another --output")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        with _View(capture, output.parent, files, page_size, table_page_size) as view:
            view.write(_DirSink(tmp))
        if output.exists():
            shutil.rmtree(output)
        os.replace(tmp, output)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return view.result(output)


class LiveView:
    """The view of ``maruvan view`` (FR-EXP-11): a page is made when it is asked for, and
    files are read from the package, so that nothing is copied and a large capture opens as
    soon as its entities are read. Links to originals open in a new tab. The texts are in the
    ``language`` of the user and the times on the clock of this computer; an exported view
    goes to other people and has neither."""

    def __init__(self, capture: Path, workdir: Path, language: Language = "en") -> None:
        self._view = _View(capture, workdir, True, PAGE_SIZE, TABLE_PAGE_SIZE, live=language)
        self._lock = threading.Lock()
        """Requests come from several threads, and they share one SQLite connection."""
        try:
            self._view.load()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._view.__exit__()

    def page(self, name: str) -> str | None:
        """An HTML page of the view by its file name."""
        with self._lock:
            return self._view.page(name)

    def place(self, entity_id: str) -> str | None:
        """The page of the view that has an entity, with the anchor of the entity."""
        with self._lock:
            found = self._view._lookup(entity_id)
        return None if found is None else found[1]

    def file(self, path: str) -> tuple[Path, str] | None:
        """The file of the package behind a link of the view (``data/…``) and its type."""
        if path not in self._view.linked:
            return None
        source = self._view.source(path)
        if source is None:
            return None
        with self._lock:
            return source, self._view.mime(path)


class _View:
    def __init__(
        self,
        capture: Path,
        workdir: Path,
        files: bool,
        page_size: int,
        table_page_size: int,
        *,
        live: Language | None = None,
    ) -> None:
        self.capture = capture
        self.root = capture.resolve()
        self.files = files
        self.sizes = {"table": max(1, table_page_size), "items": max(1, page_size)}
        self.manifest: dict[str, Any] = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        self.project = stored_project(capture)
        self.warnings = personal_data_warnings(capture)
        self._tmp = tempfile.TemporaryDirectory(prefix=".maruvan-view-", dir=workdir)
        self.db = sqlite3.connect(
            Path(self._tmp.name) / "view.sqlite", check_same_thread=live is None
        )
        self.live = live
        """The language of a view made page by page; None for an exported one."""
        self.sections: dict[str, _Section] = {}
        self.kinds: dict[str, int] = {}
        self.entities = 0
        self.linked: set[str] = set()
        self.holders: dict[str, Path] = {}
        """The folders of the captures that have what did not change, by their ids."""
        self.pages = 0

    def __enter__(self) -> _View:
        return self

    def __exit__(self, *exc: object) -> None:
        self.db.close()
        self._tmp.cleanup()

    def result(self, path: Path) -> ViewResult:
        return ViewResult(path, self.entities, self.pages, len(self.linked))

    # -- loading -----------------------------------------------------------------------------

    def load(self) -> None:
        db = self.db
        db.execute(
            "CREATE TABLE entities (seq INTEGER PRIMARY KEY, id TEXT, kind TEXT, section TEXT, "
            "sort_key TEXT, path TEXT, page INTEGER, data TEXT)"
        )
        from .chain import whole_entities  # which needs this module

        if has_entities(self.capture) or (self.capture / "data" / CHECKED).exists():
            rows: list[tuple[Any, ...]] = []
            for entity in whole_entities(self.capture):
                rows.append(self._row(self._held(entity)))
                if len(rows) >= 1000:
                    db.executemany(
                        "INSERT INTO entities (id, kind, section, sort_key, path, data) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        rows,
                    )
                    rows = []
            db.executemany(
                "INSERT INTO entities (id, kind, section, sort_key, path, data) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
        db.execute("CREATE INDEX entities_id ON entities (id)")
        db.execute("CREATE INDEX entities_section ON entities (section, sort_key, seq)")
        self.kinds = dict(
            db.execute("SELECT kind, count(*) FROM entities GROUP BY kind ORDER BY kind")
        )
        self.entities = sum(self.kinds.values())
        for key in SECTIONS:
            (count,) = db.execute(
                "SELECT count(*) FROM entities WHERE section = ?", (key,)
            ).fetchone()
            if count:
                size = self.sizes["table" if key in ("files", "other") else "items"]
                self.sections[key] = _Section(key, count, -(-count // size))
                self._paginate(key, size)
        db.execute("CREATE INDEX entities_page ON entities (section, page, sort_key, seq)")
        if self.live:
            db.execute("CREATE INDEX entities_path ON entities (path) WHERE path IS NOT NULL")
        if self.files:
            for (path,) in db.execute("SELECT DISTINCT path FROM entities WHERE path IS NOT NULL"):
                if self.source(path) is not None:
                    self.linked.add(path)

    def _held(self, entity: dict[str, Any]) -> dict[str, Any]:
        """An entity that did not change and that another capture has (FR-VER-02). Its files
        are in the view in a folder with the id of that capture."""
        held = entity.pop("_held", None)
        if held is None:
            return entity
        name, folder = str(held["capture_id"]), held["folder"]
        entity["held_by"] = {"capture_id": name, "available": folder is not None}
        file = entity.get("file")
        if folder is not None and isinstance(file, dict) and file.get("path"):
            self.holders[name] = Path(folder).resolve()
            entity["file"] = {**file, "path": f"{name}/{file['path']}"}
        return entity

    def _row(self, entity: dict[str, Any]) -> tuple[Any, ...]:
        kind = str(entity.get("kind"))
        file = entity.get("file") if isinstance(entity.get("file"), dict) else None
        path = str(file["path"]) if file and file.get("path") else None
        sort_key: str | None
        if kind in CONTENT_KINDS:
            section = kind
            if kind == "page":
                sort_key = str(entity.get("title") or entity.get("native_id") or "").casefold()
            else:
                created = entity.get("created_at")
                sort_key = str(created) if created else None
        elif kind in FILE_KINDS:
            section = "files"
            sort_key = path or str(entity.get("native_id") or "")
        else:
            section = "other"
            name = entity.get("title") or entity.get("native_id") or ""
            sort_key = f"{kind}\0{name}"
        data = json.dumps(entity, ensure_ascii=False)
        return (entity.get("id"), kind, section, sort_key, path, data)

    def _paginate(self, section: str, size: int) -> None:
        seqs = [
            seq
            for (seq,) in self.db.execute(
                "SELECT seq FROM entities WHERE section = ? "
                "ORDER BY sort_key IS NULL, sort_key, seq",
                (section,),
            )
        ]
        self.db.executemany(
            "UPDATE entities SET page = ? WHERE seq = ?",
            ((n // size + 1, seq) for n, seq in enumerate(seqs)),
        )

    def source(self, path: str) -> Path | None:
        name, _, rest = path.partition("/")
        if name in self.holders:
            return packaged_file(self.holders[name], rest)
        return packaged_file(self.root, path)

    # -- writing -----------------------------------------------------------------------------

    def write(self, sink: _Sink) -> None:
        self.load()
        sink.write_text("index.html", self._index())
        self.pages = 1
        for section in self.sections.values():
            for page in range(1, section.pages + 1):
                sink.write_text(section.page_name(page), self._page(section, page))
                self.pages += 1
        for path in sorted(self.linked):
            source = self.source(path)
            if source is not None:
                sink.copy(path, source)
        sink.write_text(VIEW_MARKER, json.dumps(self._marker(), ensure_ascii=False, indent=2))

    def page(self, name: str) -> str | None:
        """A page by its file name: the first one, or a page of a section."""
        if name == "index.html":
            return self._index()
        slug, _, number = name.removesuffix(".html").rpartition("-")
        for section in self.sections.values():
            if SLUGS[section.key] == slug and number.isdecimal():
                page = int(number)
                if name == section.page_name(page) and 1 <= page <= section.pages:
                    return self._page(section, page)
        return None

    def mime(self, path: str) -> str:
        """The type of a file, as the entity that has it says."""
        row = self.db.execute("SELECT data FROM entities WHERE path = ? LIMIT 1", (path,))
        found = row.fetchone()
        return file_mime(json.loads(found[0])["file"]) if found is not None else ""

    def _marker(self) -> dict[str, Any]:
        return {
            "maruvan_view_version": VIEW_VERSION,
            "software": f"maruvan {__version__}",
            "generated_at": utc_now(),
            "capture_id": self.manifest.get("capture_id"),
            "project": self.manifest.get("project", {}).get("name"),
            "entities": self.entities,
            "pages": self.pages,
            "files_included": self.files,
            "files": len(self.linked),
            "warnings": self.warnings,
        }

    def t(self, text: str) -> str:
        return translate(text, self.live or "en")

    def _time(self, value: Any) -> str:
        text = str(value or "")
        if not text:
            return ""
        shown = local_time(text) if self.live else text.replace("T", " ")
        return f'<time datetime="{_e(text)}">{_e(shown)}</time>'

    def _size(self, size: int) -> str:
        amount, unit = _size(size).split(" ")
        return f"{amount if self.live in (None, 'en') else amount.replace('.', ',')} {self.t(unit)}"

    def _title(self) -> str:
        project = self.manifest.get("project", {})
        return str(project.get("title") or project.get("name") or "Maruvan capture")

    def _document(self, title: str, body: str) -> str:
        if self.live:
            # the frame may show nothing but this view: every link out of it needs a tab.
            # content_html comes from our sanitizer, which writes links in this one form
            body = EXTERNAL_LINK.sub('<a target="_blank" ', body)
        return (
            "<!DOCTYPE html>\n"
            f'<html lang="{self.live or "und"}">\n<head>\n<meta charset="utf-8">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="referrer" content="no-referrer">\n'
            f'<meta name="generator" content="maruvan {_e(__version__)}">\n'
            f"<title>{_e(title)}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n"
            f"{self._bar()}<main>\n{body}\n</main>\n</body>\n</html>\n"
        )

    def _bar(self) -> str:
        links = [f'<a href="index.html">{self.t("Overview")}</a>']
        for section in self.sections.values():
            links.append(
                f'<a href="{section.page_name(1)}">{self.t(SECTIONS[section.key])}</a>'
                f' <span class="muted">{section.count}</span>'
            )
        return f'<nav class="bar">{"".join(f"<span>{link}</span>" for link in links)}</nav>\n'

    def _index(self) -> str:
        manifest = self.manifest
        project = manifest.get("project", {})
        parts = [f"<h1>{_e(self._title())}</h1>"]
        description = self.project.get("description")
        if description:
            parts.append(f'<p class="muted text">{_e(mask_urls_in_text(str(description)))}</p>')
        warnings = self.warnings
        if self.live:
            warnings = [self.t(WARNINGS[one]) for one in personal_data_reasons(self.capture)]
        parts.extend(f'<p class="warning">{self.t("Warning")}: {_e(w)}</p>' for w in warnings)
        source = project.get("input_url") or project.get("input_path")
        about = [
            ("Source", _link(mask_url(source)) if project.get("input_url") else _e(source)),
            ("Project", _e(project.get("name"))),
            ("Collection", _e(project.get("collection"))),
            (
                "Strategy",
                _e(
                    f"{manifest.get('strategy', {}).get('id')} "
                    f"{manifest.get('strategy', {}).get('version', '')}".strip()
                ),
            ),
            ("Capture", f"<code>{_e(manifest.get('capture_id'))}</code>"),
            ("Started", self._time(manifest.get("started_at"))),
            ("Finished", self._time(manifest.get("finished_at"))),
            ("Status", _e(self.t(str(manifest.get("status") or "")))),
        ]
        coverage = manifest.get("coverage") or {}
        if coverage.get("complete") is False:
            about.append(("Coverage", self.t("incomplete: some items were not captured")))
        if manifest.get("mode") == "incremental":
            about.append(("Mode", self.t(PART_OF_CHAIN)))
        if manifest.get("operator"):
            about.append(("Operator", _e(manifest["operator"].get("label"))))
        kinds = ", ".join(f"{self.t(kind)} {count}" for kind, count in self.kinds.items())
        about.append(("Entities", _e(kinds) or self.t("none")))
        rows = "".join(f"<dt>{self.t(name)}</dt><dd>{value}</dd>" for name, value in about if value)
        parts.append(f'<dl class="about">{rows}</dl>')
        parts.extend(self._header_cards())
        if self.sections:
            items = "".join(
                f'<li><a href="{s.page_name(1)}">{self.t(SECTIONS[s.key])}</a> '
                f'<span class="muted">{s.count}</span></li>'
                for s in self.sections.values()
            )
            parts.append(f'<h2>{self.t("Contents")}</h2><ul class="sections">{items}</ul>')
        else:
            empty = self.t("This capture has no normalized entities to show.")
            parts.append(f"<p>{empty}</p>")
        if self.live:  # the page around this one says the rest
            return self._document(self._title(), "\n".join(parts))
        if (self.capture / "data" / "web" / "datapackage.json").exists():
            parts.append(
                "<p>The capture has a web copy: export it with "
                "<code>maruvan export --format wacz</code> and open the WACZ file in "
                "ReplayWeb.page.</p>"
            )
        if self.sections.get("files") and not self.files:
            parts.append(
                '<p class="muted">Files and media are not included in this view; '
                "they are in the BagIt package under <code>data/</code>.</p>"
            )
        parts.append(
            f'<footer class="muted">Static view made by Maruvan {_e(__version__)} on '
            f"{_e(utc_now())}. It runs no scripts and makes no requests. Files under "
            "<code>data/</code> are copies from the BagIt package of the capture, with "
            "the same paths; their checksums are in <code>manifest-sha256.txt</code> of the "
            "package.</footer>"
        )
        return self._document(self._title(), "\n".join(parts))

    def _header_cards(self) -> Iterator[str]:
        rows = self.db.execute(
            "SELECT data FROM entities WHERE kind IN (?, ?) ORDER BY seq LIMIT ?",
            (*HEADER_KINDS, MAX_HEADER_CARDS),
        )
        for (data,) in rows:
            entity = json.loads(data)
            extra = entity.get("extra") or {}
            meta = [f'<span class="badge">{_e(self.t(str(entity.get("kind"))))}</span>']
            if entity.get("url"):
                meta.append(_link(mask_url(str(entity["url"]))))
            subscribers = extra.get("subscribers") if isinstance(extra, dict) else None
            if subscribers is not None:
                meta.append(f"{self.t('subscribers')}: {_e(subscribers)}")
            text = entity.get("text")
            yield (
                f'<div class="card"><h2>{_e(entity.get("title") or entity.get("native_id"))}'
                f'</h2><div class="meta">{"".join(f"<span>{m}</span>" for m in meta)}</div>'
                + (f'<p class="text">{_e(text)}</p>' if text else "")
                + "</div>"
            )

    def _page(self, section: _Section, page: int) -> str:
        size = self.sizes["table" if section.key in ("files", "other") else "items"]
        rows = self.db.execute(
            "SELECT data FROM entities WHERE section = ? AND page = ? "
            "ORDER BY sort_key IS NULL, sort_key, seq",
            (section.key, page),
        )
        entities = [json.loads(data) for (data,) in rows]
        start = (page - 1) * size + 1
        heading = (
            f"<h1>{self.t(SECTIONS[section.key])}</h1>"
            f'<p class="muted">{start}–{start + len(entities) - 1} {self.t("of")} '
            f"{section.count}</p>"
        )
        nav = self._pager(section, page)
        if section.key == "files":
            body = self._files_table(entities)
        elif section.key == "other":
            body = self._other_table(entities)
        else:
            body = "\n".join(self._item(entity) for entity in entities)
        title = f"{self.t(SECTIONS[section.key])} {page}/{section.pages} — {self._title()}"
        return self._document(title, f"{heading}{nav}\n{body}\n{nav}")

    # -- entities ----------------------------------------------------------------------------

    def _lookup(self, entity_id: Any) -> tuple[dict[str, Any], str] | None:
        """An entity by id and the link to it inside the view."""
        if not isinstance(entity_id, str):
            return None
        row = self.db.execute(
            "SELECT data, section, page FROM entities WHERE id = ? LIMIT 1", (entity_id,)
        ).fetchone()
        if row is None:
            return None
        data, section, page = row
        name = _Section(section, 0, 0).page_name(page)
        return json.loads(data), f"{name}#{_anchor(entity_id)}"

    def _ref(self, entity_id: Any, label: str) -> str:
        found = self._lookup(entity_id)
        if found is None:
            return ""
        entity, href = found
        name = entity.get("title") or entity.get("native_id") or entity_id
        return f'<span>{self.t(label)} <a href="{_e(href)}">{_e(_short(str(name)))}</a></span>'

    def _item(self, entity: dict[str, Any]) -> str:
        entity_id = str(entity.get("id"))
        meta = [f'<span class="badge">{_e(self.t(str(entity.get("kind"))))}</span>']
        author = entity.get("author") or {}
        if isinstance(author, dict) and (author.get("name") or author.get("native_id")):
            name = _e(author.get("name") or author.get("native_id"))
            if author.get("name") and author.get("native_id"):
                name += f' <span class="muted">{_e(author["native_id"])}</span>'
            meta.append(f"<span>{name}</span>")
        extra = entity.get("extra")
        extra = extra if isinstance(extra, dict) else {}
        for field in ("to", "cc"):
            if extra.get(field):
                meta.append(f"<span>{self.t(field)} {_e(_addresses(extra[field]))}</span>")
        if entity.get("created_at"):
            meta.append(self._time(entity["created_at"]))
        if entity.get("edited_at"):
            meta.append(f"<span>{self.t('edited')} {self._time(entity['edited_at'])}</span>")
        if entity.get("deleted_detected_at"):
            detected = self._time(entity["deleted_detected_at"])
            meta.append(f"<span>{self.t('deleted (detected')} {detected})</span>")
        if entity.get("url"):
            meta.append(_link(mask_url(str(entity["url"])), self.t("original")))
        meta.append(f'<a href="#{_anchor(entity_id)}">#</a>')
        parts = [f'<article class="item" id="{_anchor(entity_id)}">']
        parts.append(f'<div class="meta">{"".join(meta)}</div>')
        if entity.get("title"):
            parts.append(f"<h3>{_e(entity['title'])}</h3>")
        if entity.get("content_html"):
            # sanitized when the entity was built (FR-ENT-04); the CSP blocks the rest
            parts.append(f'<div class="content">{self._content(entity["content_html"])}</div>')
        elif entity.get("text"):
            parts.append(f'<div class="content text">{_e(entity["text"])}</div>')
        attachments = [a for a in entity.get("attachments") or [] if isinstance(a, dict)]
        if attachments:
            items = "".join(f"<li>{self._attachment(a)}</li>" for a in attachments)
            parts.append(f'<ul class="attachments">{items}</ul>')
        footer: list[str] = []
        metrics = entity.get("metrics") or {}
        if isinstance(metrics, dict):
            footer.extend(
                f"<span>{_e(name)}: {_e(_plain(value))}</span>" for name, value in metrics.items()
            )
        footer.append(self._ref(entity.get("reply_to_id"), "reply to"))
        if entity.get("thread_id") != entity.get("id"):
            footer.append(self._ref(entity.get("thread_id"), "thread"))
        parent = self._lookup(entity.get("parent_id"))
        if parent is not None and parent[0].get("kind") not in HEADER_KINDS:
            footer.append(self._ref(entity.get("parent_id"), "in"))
        file = entity.get("file")
        if isinstance(file, dict) and file.get("path"):
            footer.append(f"<span>{self.t('source file')} {self._file_link(file)}</span>")
        if held := entity.get("held_by"):
            footer.append(f"<span>{self._held_note(held)}</span>")
        footer = [item for item in footer if item]
        if footer:
            parts.append(f'<div class="meta">{"".join(footer)}</div>')
        parts.append(self._details(entity))
        parts.append("</article>")
        return "".join(parts)

    def _content(self, text: str) -> str:
        """A text with the links to files that did not change led to the captures that have
        them."""
        if not self.holders:
            return text

        def lead(link: re.Match[str]) -> str:
            path = unquote(html.unescape(link[2]))
            for name in () if path in self.linked else self.holders:
                if f"{name}/{path}" in self.linked:
                    return f'{link[1]}{_e(quote(f"{name}/{path}"))}"'
            return link[0]

        return LOCAL_LINK.sub(lead, text)

    def _held_note(self, held: dict[str, Any]) -> str:
        """Which capture has what did not change."""
        note = self.t(UNCHANGED if held["available"] else AWAY)
        return f"{note} <code>{_e(held['capture_id'])}</code>"

    def _attachment(self, ref: dict[str, Any]) -> str:
        role = _e(self.t(str(ref.get("role") or "attachment")))
        found = self._lookup(ref.get("entity_id"))
        if found is None:
            return f'<span class="muted">{role}: {self.t("not in this capture")}</span>'
        entity, href = found
        file = entity.get("file")
        if not isinstance(file, dict) or not file.get("path"):
            name = entity.get("title") or entity.get("native_id")
            return f'<span class="muted">{role}:</span> <a href="{_e(href)}">{_e(name)}</a>'
        path = str(file["path"])
        if path not in self.linked:
            link = self._file_link(file, entity.get("title"))
            return f'<span class="muted">{role}:</span> {link}'
        url = _e(quote(path))
        alt = _e(entity.get("title") or PurePosixPath(path).name)
        mime = file_mime(file)
        if mime.startswith("image/"):
            return f'<a href="{url}"><img src="{url}" alt="{alt}" loading="lazy"></a>'
        if mime.startswith("video/"):
            return f'<video controls preload="metadata" src="{url}" title="{alt}"></video>'
        if mime.startswith("audio/"):
            return f'<audio controls preload="metadata" src="{url}" title="{alt}"></audio>'
        return f'<span class="muted">{role}:</span> {self._file_link(file, entity.get("title"))}'

    def _file_link(self, file: dict[str, Any], label: Any = None, note: bool = True) -> str:
        """A link to the copy of a file (``download``: files are not opened in place) or its
        name when the copy is not in the view; ``note`` adds size and type."""
        path = str(file["path"])
        name = _e(label or PurePosixPath(path).name)
        size = file.get("size")
        info = ", ".join(
            part
            for part in (self._size(size) if isinstance(size, int) else "", file_mime(file))
            if part
        )
        note_html = f' <span class="muted">({_e(info)})</span>' if info and note else ""
        if path in self.linked:
            return f'<a href="{_e(quote(path))}" download>{name}</a>{note_html}'
        return f"{name}{note_html}"

    def _files_table(self, entities: list[dict[str, Any]]) -> str:
        from .recorded import place_of  # which needs this module

        rows = []
        for entity in entities:
            file = entity.get("file") if isinstance(entity.get("file"), dict) else None
            if file and file.get("path"):
                name = self._file_link(file, entity.get("title"), note=False)
                shown = str(file["path"])
                path = f'<br><span class="muted">{_e(shown[shown.find("data/") + 5 :])}</span>'
                size = self._size(file["size"]) if isinstance(file.get("size"), int) else ""
                sha = str(file.get("sha256") or "")
                check = {True: " ✓", False: f" ✗ {self.t('mismatch')}"}.get(
                    file.get("checksum_match"), ""
                )
                digest = f'<code title="{_e(sha)}">{_e(sha[:12])}</code>{check}' if sha else ""
                mime = file_mime(file)
            else:
                name = _e(entity.get("title") or entity.get("native_id"))
                note = "in the WARC files" if place_of(entity) else "not downloaded"
                path = f'<br><span class="muted">{self.t(note)}</span>'
                size = digest = mime = ""
            if held := entity.get("held_by"):
                if not held["available"]:
                    path = ""
                path += f'<br><span class="muted">{self._held_note(held)}</span>'
            original = (
                _link(mask_url(str(entity["url"])), self.t("original")) if entity.get("url") else ""
            )
            parent = self._ref(entity.get("parent_id"), "")
            rows.append(
                f'<tr id="{_anchor(str(entity.get("id")))}"><td>{name}{path}</td>'
                f'<td class="num">{_e(size)}</td><td>{_e(mime)}</td>'
                f"<td>{self._time(entity.get('created_at'))}</td><td>{digest}</td>"
                f"<td>{original}</td><td>{parent}</td></tr>"
            )
        head = "".join(
            f"<th>{self.t(name)}</th>"
            for name in ("Name", "Size", "Type", "Date", "SHA-256", "Original", "Part of")
        )
        return f'<div class="table"><table><tr>{head}</tr>{"".join(rows)}</table></div>'

    def _other_table(self, entities: list[dict[str, Any]]) -> str:
        rows = []
        for entity in entities:
            original = (
                _link(mask_url(str(entity["url"])), self.t("original")) if entity.get("url") else ""
            )
            rows.append(
                f'<tr id="{_anchor(str(entity.get("id")))}">'
                f"<td>{_e(self.t(str(entity.get('kind'))))}</td>"
                f"<td>{_e(entity.get('title') or '')}{self._details(entity)}</td>"
                f"<td><code>{_e(entity.get('native_id'))}</code></td>"
                f"<td>{original}</td><td>{self._ref(entity.get('parent_id'), '')}</td></tr>"
            )
        head = "".join(
            f"<th>{self.t(name)}</th>"
            for name in ("Kind", "Title", "Native id", "Original", "Part of")
        )
        return f'<div class="table"><table><tr>{head}</tr>{"".join(rows)}</table></div>'

    def _pager(self, section: _Section, page: int) -> str:
        if section.pages <= 1:
            return ""
        shown = sorted(
            {1, section.pages, *range(max(1, page - 3), min(section.pages, page + 3) + 1)}
        )
        links = []
        if page > 1:
            links.append(f'<a href="{section.page_name(page - 1)}">← {self.t("previous")}</a>')
        last = 0
        for number in shown:
            if number - last > 1:
                links.append('<span class="muted">…</span>')
            if number == page:
                links.append(f"<strong>{number}</strong>")
            else:
                links.append(f'<a href="{section.page_name(number)}">{number}</a>')
            last = number
        if page < section.pages:
            links.append(f'<a href="{section.page_name(page + 1)}">{self.t("next")} →</a>')
        return f'<nav class="pages">{"".join(links)}</nav>'

    def _details(self, entity: dict[str, Any]) -> str:
        """Provenance and platform fields of an entity, folded."""
        shown = {
            key: entity[key]
            for key in ("native_id", "platform", "lang", "raw_ref", "extra")
            if entity.get(key) not in (None, "", {}, [])
        }
        text = json.dumps(mask_urls(shown), ensure_ascii=False, indent=2)
        return f"<details><summary>{self.t('Details')}</summary><pre>{_e(text)}</pre></details>"


def packaged_file(root: Path, path: str) -> Path | None:
    """The file in the package for ``file.path``, or None if it is missing or unsafe: the
    entities may come from somebody else. ``root`` is the resolved folder of the capture."""
    pure = PurePosixPath(path)
    if pure.is_absolute() or "\\" in path or ".." in pure.parts or pure.parts[:1] != ("data",):
        return None
    source = root / pure
    try:
        if source.is_symlink() or not source.is_file():
            return None
        source.resolve().relative_to(root)
    except (OSError, ValueError):
        return None
    return source


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _anchor(entity_id: str) -> str:
    return "e-" + _e(entity_id)


def _link(url: Any, label: str | None = None) -> str:
    """A link to the original. Only http, https and mailto become links."""
    text = str(url or "")
    if not text.lower().startswith(("http://", "https://", "mailto:")):
        return _e(label or text)
    return f'<a href="{_e(text)}" rel="noreferrer noopener nofollow">{_e(label or text)}</a>'


def _addresses(value: Any) -> str:
    """Recipients of a mail message: ``[{"name", "address"}]`` as a short line."""
    if not isinstance(value, list):
        return _short(_plain(value))
    names = [
        str(item.get("name") or item.get("address")) if isinstance(item, dict) else str(item)
        for item in value
    ]
    return _short(", ".join(names), 120)


def _plain(value: Any) -> str:
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def file_mime(file: dict[str, Any]) -> str:
    """The type of a saved file: from its name when the server gave a type that says nothing."""
    mime = str(file.get("mime") or "")
    if mime.lower() in GENERIC_MIME:
        guessed, _ = mimetypes.guess_type(str(file.get("path") or ""), strict=False)
        return guessed or mime
    return mime


PROGRAMS = frozenset({
    "apk", "app", "appimage", "appx", "bat", "bin", "chm", "cmd", "com", "command", "cpl",
    "deb", "dll", "dmg", "docm", "exe", "gadget", "hta", "inf", "ipa", "iso", "jar", "js",
    "jse", "lnk", "msc", "msi", "msix", "msp", "pif", "pkg", "pl", "ps1", "pptm", "psm1", "py",
    "reg", "rpm", "run", "scf", "scr", "sh", "url", "vb", "vbe", "vbs", "workflow", "ws", "wsf",
    "wsh", "xlsm", "xpi",
})  # fmt: skip
"""Extensions of files that run something when they are opened, macros included."""


def is_program(name: str) -> bool:
    """Whether a page warns before the download of a file (FR-VIEW-33). The name decides, as it
    does for the system that opens the file, not the type that the source gave."""
    stem, _, extension = name.rstrip(" .").rpartition(".")
    return bool(stem) and extension.lower() in PROGRAMS


def _size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1000:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"
