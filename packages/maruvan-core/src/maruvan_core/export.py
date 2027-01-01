"""Finding captures and exporting them (spec section 12.1).

Formats: WACZ, BagIt ZIP, entities as JSON Lines or CSV, and the static HTML view
(:mod:`maruvan_core.view`).
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import shutil
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any, Literal

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from .errors import UsageError
from .package import UNFINISHED, is_companion
from .rebuilt import PACKAGE_ENTITIES, entities_path, rebuilt_info
from .storage import Storage, read_id

MANIFEST = "maruvan.json"
WACZ_REQUIRED = ("datapackage.json", "pages/pages.jsonl")
STORED_PREFIXES = ("archive/", "indexes/")
EXPORT_FORMATS = ("wacz", "bagit", "jsonl", "csv", "html")
EXTENSIONS = {"wacz": ".wacz", "bagit": ".zip", "jsonl": ".jsonl", "csv": ".csv", "html": "-view"}

PERSONAL_DATA_STRATEGIES = frozenset({"import.mail", "import.google.takeout"})
"""Imports of personal archives: mail and Google accounts hold data of other people."""
CHAT_IMPORTS = frozenset({"import.telegram_desktop"})
"""Imports of a chat, which is personal unless everybody can read it in Telegram."""

CSV_COLUMNS = (
    "id",
    "project_id",
    "kind",
    "platform",
    "native_id",
    "url",
    "parent_id",
    "thread_id",
    "reply_to_id",
    "author_native_id",
    "author_name",
    "author_entity_id",
    "created_at",
    "edited_at",
    "title",
    "text",
    "content_html",
    "lang",
    "attachments",
    "metrics",
    "file_path",
    "file_size",
    "file_mime",
    "file_sha256",
    "file_source_checksums",
    "file_checksum_match",
    "extra",
    "raw_ref_capture_id",
    "raw_ref_artifact",
    "raw_ref_locator",
    "first_seen_capture_id",
    "last_seen_capture_id",
    "deleted_detected_at",
    "content_hash",
)
"""Columns of the CSV export: entity fields, ``author``, ``file`` and ``raw_ref`` flattened."""

FLATTENED = ("author", "file", "raw_ref")


def capture_dirs(project_dir: Path) -> list[Path]:
    """Finished captures of a project, oldest first."""
    captures = project_dir / "captures"
    if not captures.is_dir():
        return []
    return sorted(
        p
        for p in captures.iterdir()
        if p.is_dir() and not p.name.endswith(UNFINISHED) and (p / MANIFEST).exists()
    )


def capture_summary(path: Path) -> dict[str, Any]:
    """Short description of a capture directory, also for interrupted ones."""
    state = "complete"
    if path.name.endswith(".partial"):
        state = "interrupted"
    elif path.name.endswith(".abandoned"):
        state = "abandoned"
    manifest_path = path / MANIFEST
    # a run that was killed before the rename leaves the manifest of an unfinished capture
    if state != "complete" or not manifest_path.exists():
        resume = path / "maruvan-resume.json"
        info = json.loads(resume.read_text(encoding="utf-8")) if resume.exists() else {}
        return {
            "capture_id": info.get("capture_id"),
            "path": str(path),
            "status": state,
            "strategy": info.get("strategy"),
            "started_at": info.get("started_at"),
        }
    from .chain import is_incremental, unchanged_kinds  # which needs this module

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    stats = manifest.get("stats", {})
    rebuilt = rebuilt_info(path)
    linked = {}
    if is_incremental(manifest):
        linked = {
            "parent_capture_id": manifest["parent_capture_id"],
            "unchanged": unchanged_kinds(manifest),
        }
    return {
        "capture_id": manifest["capture_id"],
        "path": str(path),
        "status": manifest["status"],
        "strategy": manifest["strategy"]["id"],
        "started_at": manifest["started_at"],
        "finished_at": manifest.get("finished_at"),
        "mode": manifest.get("mode") or "full",
        **linked,
        "bytes": sum(a["bytes"] for a in manifest.get("artifacts", [])),
        "entities": stats.get("entities", {}),
        "has_web": (path / "data" / "web" / "datapackage.json").exists(),
        # entities made again by `maruvan normalize`, and by which Maruvan (ADR-0036)
        **(
            {
                "normalized": {
                    key: rebuilt.get(key) for key in ("created_at", "maruvan_version", "entities")
                }
            }
            if rebuilt is not None
            else {}
        ),
    }


def list_captures(project_dir: Path) -> list[dict[str, Any]]:
    captures = project_dir / "captures"
    if not captures.is_dir():
        return []
    return [capture_summary(p) for p in sorted(captures.iterdir()) if p.is_dir()]


def find_project(storage: Storage, name: str, collection: str | None = None) -> Path:
    if collection:
        directory = storage.project_dir(collection, name)
        if not (directory / "project.yaml").exists():
            raise UsageError(f"project {name!r} not found in collection {collection!r}")
        return directory
    found = sorted((storage.root / "collections").glob(f"*/projects/{name}/project.yaml"))
    if not found:
        raise UsageError(f"project {name!r} not found in {storage.root}")
    if len(found) > 1:
        collections = ", ".join(p.parents[2].name for p in found)
        raise UsageError(
            f"project {name!r} exists in several collections ({collections}); use --collection"
        )
    return found[0].parent


def find_project_by_id(storage: Storage, project_id: str) -> Path | None:
    """The project with this id, under whatever name and collection it has here."""
    for path in sorted(storage.root.glob("collections/*/projects/*/project.yaml")):
        try:
            if read_id(path.read_text(encoding="utf-8")) == project_id:
                return path.parent
        except (OSError, UnicodeDecodeError):
            continue
    return None


def find_capture(storage: Storage, ref: str, collection: str | None = None) -> Path:
    """A capture by path, by capture id (``cap_…``) or the latest capture of a project."""
    as_path = Path(ref)
    if as_path.is_dir() and (as_path / MANIFEST).exists():
        return as_path.resolve()
    if ref.startswith("cap_"):
        matches = sorted((storage.root / "collections").glob(f"*/projects/*/captures/*-{ref}"))
        matches = [m for m in matches if (m / MANIFEST).exists()]
        if not matches:
            raise UsageError(f"capture {ref} not found in {storage.root}")
        return matches[0]
    captures = capture_dirs(find_project(storage, ref, collection))
    if not captures:
        raise UsageError(f"project {ref!r} has no finished captures yet")
    return captures[-1]


def check_format(fmt: str) -> str:
    if fmt not in EXPORT_FORMATS:
        raise UsageError(f"unknown export format {fmt!r}: use {', '.join(EXPORT_FORMATS)}")
    return fmt


def default_output(capture: Path, fmt: str, directory: Path) -> Path:
    """``<project>-<timestamp>.<ext>``; the HTML view is a folder ``<project>-<timestamp>-view``."""
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    stamp = capture.name.split("-", 1)[0]
    return directory / f"{manifest['project']['name']}-{stamp}{EXTENSIONS[check_format(fmt)]}"


def export_capture(capture: Path, fmt: str, output: Path, *, files: bool = True) -> Path:
    """Export a capture; ``files`` applies to the HTML view: copy media and files into it."""
    if output.resolve().is_relative_to(capture.resolve()):
        # a finalized package is never changed (FR-STO-05)
        raise UsageError(f"{output} is inside the capture: choose an output outside it")
    if fmt == "wacz":
        return export_wacz(capture, output)
    if fmt == "bagit":
        return export_bagit(capture, output)
    if fmt == "jsonl":
        return export_jsonl(capture, output)
    if fmt == "csv":
        return export_csv(capture, output)
    if fmt == "html":
        from .view import export_view

        return export_view(capture, output, files=files).path
    check_format(fmt)
    raise AssertionError(fmt)  # pragma: no cover - every format is handled above


def output_size(path: Path) -> int:
    """Bytes of an export: a file, or all files of a folder (the HTML view)."""
    if path.is_dir():
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return path.stat().st_size


def export_wacz(capture: Path, output: Path) -> Path:
    """Zip ``data/web`` as WACZ 1.1.1."""
    if not has_web(capture):
        raise UsageError(f"{capture.name} has no web capture: WACZ needs data/web (web strategies)")
    with _atomic(output) as tmp, tmp.open("wb") as file:
        write_wacz(capture, file)
    return output


def has_web(capture: Path) -> bool:
    """True if the capture holds a web copy that a WACZ can be made of."""
    return all((capture / "data" / "web" / name).exists() for name in WACZ_REQUIRED)


def write_wacz(capture: Path, file: IO[bytes]) -> None:
    """Write the WACZ to a file or to a stream that cannot seek, such as a socket. WARC files
    and indexes are stored uncompressed.

    That of an incremental capture has everything that the site had at its time: the records of
    what did not change are copied from the captures that have them (FR-VER-08)."""
    from .wacz import DATAPACKAGE, DIGEST, INDEX, described  # they need the chain, as above
    from .webchain import whole_index

    web = capture / "data" / "web"
    files = sorted(p for p in web.rglob("*") if p.is_file() and not is_companion(p))
    whole = whole_index(web)
    with zipfile.ZipFile(file, "w") as archive:
        if whole is not None:
            files = [
                path
                for path in files
                if path.relative_to(web).as_posix() not in (DATAPACKAGE, DIGEST, INDEX)
            ]

            def create(name: str) -> IO[bytes]:
                return archive.open(
                    zipfile.ZipInfo(name, time.localtime()[:6]), "w", force_zip64=True
                )

            with whole:

                def add(name: str) -> IO[bytes]:
                    return create(f"archive/{name}")

                added = whole.write_repeats(add) | whole.copy_records(add)
                sums = {f"archive/{name}": told for name, told in added.items()}
                digest, size = hashlib.sha256(), 0
                with create(INDEX) as out:
                    for line in whole.lines():
                        data = line.encode()
                        out.write(data)
                        digest.update(data)
                        size += len(data)
                sums[INDEX] = digest.hexdigest(), size
            for name, text in described(web / DATAPACKAGE, sums).items():
                archive.writestr(name, text, zipfile.ZIP_DEFLATED)
        for path in files:
            name = path.relative_to(web).as_posix()
            method = (
                zipfile.ZIP_STORED if name.startswith(STORED_PREFIXES) else zipfile.ZIP_DEFLATED
            )
            archive.write(path, name, compress_type=method)


def export_bagit(capture: Path, output: Path) -> Path:
    """The whole BagIt bag in one ZIP with a single top-level directory: the package as the
    capture made it, without rebuilt entities."""
    from .verify import payload_paths

    listed = payload_paths(capture)
    files = sorted(
        p
        for p in capture.rglob("*")
        if p.is_file() and (p.relative_to(capture).as_posix() in listed or not is_companion(p))
    )
    with _atomic(output) as tmp, zipfile.ZipFile(tmp, "w") as archive:
        for path in files:
            name = f"{capture.name}/{path.relative_to(capture).as_posix()}"
            compressed = path.suffix in (".gz", ".zip", ".wacz", ".zst") or path.name.endswith(
                ".warc.gz"
            )
            method = zipfile.ZIP_STORED if compressed else zipfile.ZIP_DEFLATED
            archive.write(path, name, compress_type=method)
    return output


def export_jsonl(capture: Path, output: Path) -> Path:
    source = _entities_file(capture)
    with _atomic(output) as tmp, gzip.open(source, "rb") as src, tmp.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    return output


def export_csv(capture: Path, output: Path) -> Path:
    """Entities as CSV (FR-EXP-03): one row per entity, columns :data:`CSV_COLUMNS`.

    Nested objects ``author``, ``file`` and ``raw_ref`` become columns of their own;
    ``attachments``, ``metrics``, ``extra`` and ``file.source_checksums`` stay JSON strings.
    UTF-8 without BOM, RFC 4180 quoting.
    """
    entities = iter_entities(capture)
    with _atomic(output) as tmp, tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for entity in entities:
            writer.writerow(entity_row(entity))
    return output


def entity_row(entity: dict[str, Any]) -> list[str]:
    """Cells of one entity in the order of :data:`CSV_COLUMNS`."""
    flat: dict[str, Any] = {}
    for key, value in entity.items():
        if key in FLATTENED and isinstance(value, dict):
            for name, item in value.items():
                flat[f"{key}_{name}"] = item
        elif key not in FLATTENED:
            flat[key] = value
    return [_cell(flat.get(column)) for column in CSV_COLUMNS]


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def iter_entities(capture: Path, *, original: bool = False) -> Iterator[dict[str, Any]]:
    """Normalized entities of a capture, read as a stream: those that ``maruvan normalize``
    rebuilt when there are any (:mod:`.rebuilt`), always the package's with ``original``."""
    source = capture / PACKAGE_ENTITIES if original else _entities_file(capture)

    def read() -> Iterator[dict[str, Any]]:
        with gzip.open(source, "rt", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)

    return read()


def has_entities(capture: Path) -> bool:
    return entities_path(capture).exists()


def _entities_file(capture: Path) -> Path:
    source = entities_path(capture)
    if not source.exists():
        raise UsageError(f"{capture.name} has no normalized entities")
    return source


def stored_project(capture: Path) -> dict[str, Any]:
    """The copy of ``project.yaml`` kept in the package, or an empty dict."""
    path = capture / "project.yaml"
    if not path.exists():
        return {}
    try:
        data = YAML(typ="safe", pure=True).load(path.read_text(encoding="utf-8"))
    except YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def credentials_used(capture: Path) -> bool:
    """True if the stored project file lists credentials (FR-EXP-08).

    Such a capture may hold private data of other people.
    """
    return bool(stored_project(capture).get("credentials"))


def export_warnings(capture: Path, fmt: str) -> list[str]:
    """What to say before an export: personal data in it (FR-EXP-08), and what is not in it
    because earlier captures have it (FR-VER-08). The HTML view and the WACZ take that from
    them."""
    from .chain import chain_of, chain_warning  # which needs this module

    warnings = personal_data_warnings(capture)
    whole = fmt in ("html", "wacz")
    if (not whole or chain_of(capture).missing) and (chain := chain_warning(capture)):
        warnings.append(chain)
    return warnings


def personal_data_warnings(capture: Path) -> list[str]:
    """Why a capture may hold personal data of other people (FR-EXP-08); empty if no reason.

    Shown before every export of such a capture and on the first page of its HTML view.
    """
    texts = {
        "credentials": "this capture was made with credentials and may contain personal data "
        "of other people (FR-EXP-08); check before sharing",
        "import": f"this capture is an import of a personal archive ({_strategy_of(capture)}) and "
        "contains personal data of other people (FR-EXP-08); check before sharing",
    }
    return [texts[reason] for reason in personal_data_reasons(capture)]


def personal_data_reasons(capture: Path) -> list[Literal["credentials", "import"]]:
    """Why a capture may hold personal data, for an interface that says it in its own words."""
    reasons: list[Literal["credentials", "import"]] = []
    if credentials_used(capture) or _recorded_logins(capture):
        reasons.append("credentials")
    if _strategy_of(capture) in PERSONAL_DATA_STRATEGIES or _private_chat(capture):
        reasons.append("import")
    return reasons


def _strategy_of(capture: Path) -> str:
    return str(_manifest(capture).get("strategy", {}).get("id", ""))


def _private_chat(capture: Path) -> bool:
    if _strategy_of(capture) not in CHAT_IMPORTS:
        return False
    chat = (_manifest(capture).get("coverage") or {}).get("chat") or {}
    return not str(chat.get("type") or "").startswith("public_")


def _recorded_logins(capture: Path) -> bool:
    """True for a web archive of another program with cookies or passwords in its records
    (ADR-0059), and for an output of wparc with records that only a login shows (ADR-0061):
    Maruvan masks or leaves out those of its own captures."""
    coverage = _manifest(capture).get("coverage") or {}
    return bool(coverage.get("requests_with_logins") or coverage.get("private_records"))


def _manifest(capture: Path) -> dict[str, Any]:
    try:
        found: dict[str, Any] = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return found


class _atomic:
    """Write to ``<output>.tmp`` and rename on success."""

    def __init__(self, output: Path) -> None:
        self.output = output
        self.tmp = output.with_name(output.name + ".tmp")

    def __enter__(self) -> Path:
        self.output.parent.mkdir(parents=True, exist_ok=True)
        return self.tmp

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is None:
            os.replace(self.tmp, self.output)
        else:
            self.tmp.unlink(missing_ok=True)
