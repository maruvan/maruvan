"""Finding captures and exporting them: WACZ, BagIt ZIP, JSON Lines (spec section 12.1)."""

from __future__ import annotations

import gzip
import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

from .errors import UsageError
from .storage import Storage

MANIFEST = "maruvan.json"
WACZ_REQUIRED = ("datapackage.json", "pages/pages.jsonl")
STORED_PREFIXES = ("archive/", "indexes/")


def capture_dirs(project_dir: Path) -> list[Path]:
    """Finished captures of a project, oldest first."""
    captures = project_dir / "captures"
    if not captures.is_dir():
        return []
    return sorted(p for p in captures.iterdir() if p.is_dir() and (p / MANIFEST).exists())


def capture_summary(path: Path) -> dict[str, Any]:
    """Short description of a capture directory, also for interrupted ones."""
    state = "complete"
    if path.name.endswith(".partial"):
        state = "interrupted"
    elif path.name.endswith(".abandoned"):
        state = "abandoned"
    manifest_path = path / MANIFEST
    if not manifest_path.exists():
        resume = path / "maruvan-resume.json"
        info = json.loads(resume.read_text(encoding="utf-8")) if resume.exists() else {}
        return {
            "capture_id": info.get("capture_id"),
            "path": str(path),
            "status": state,
            "strategy": info.get("strategy"),
            "started_at": info.get("started_at"),
        }
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    stats = manifest.get("stats", {})
    return {
        "capture_id": manifest["capture_id"],
        "path": str(path),
        "status": manifest["status"],
        "strategy": manifest["strategy"]["id"],
        "started_at": manifest["started_at"],
        "finished_at": manifest.get("finished_at"),
        "bytes": sum(a["bytes"] for a in manifest.get("artifacts", [])),
        "entities": stats.get("entities", {}),
        "has_web": (path / "data" / "web" / "datapackage.json").exists(),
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


def default_output(capture: Path, fmt: str, directory: Path) -> Path:
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    stamp = capture.name.split("-", 1)[0]
    extension = {"wacz": "wacz", "bagit": "zip", "jsonl": "jsonl"}[fmt]
    return directory / f"{manifest['project']['name']}-{stamp}.{extension}"


def export_capture(capture: Path, fmt: str, output: Path) -> Path:
    if fmt == "wacz":
        return export_wacz(capture, output)
    if fmt == "bagit":
        return export_bagit(capture, output)
    if fmt == "jsonl":
        return export_jsonl(capture, output)
    raise UsageError(f"unknown export format {fmt!r}: use wacz, bagit or jsonl")


def export_wacz(capture: Path, output: Path) -> Path:
    """Zip ``data/web`` as WACZ 1.1.1: WARC files and indexes are stored uncompressed."""
    web = capture / "data" / "web"
    if not all((web / name).exists() for name in WACZ_REQUIRED):
        raise UsageError(f"{capture.name} has no web capture: WACZ needs data/web (web strategies)")
    files = sorted(p for p in web.rglob("*") if p.is_file())
    with _atomic(output) as tmp, zipfile.ZipFile(tmp, "w") as archive:
        for path in files:
            name = path.relative_to(web).as_posix()
            method = (
                zipfile.ZIP_STORED if name.startswith(STORED_PREFIXES) else zipfile.ZIP_DEFLATED
            )
            archive.write(path, name, compress_type=method)
    return output


def export_bagit(capture: Path, output: Path) -> Path:
    """The whole BagIt bag in one ZIP with a single top-level directory."""
    files = sorted(p for p in capture.rglob("*") if p.is_file())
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
    source = capture / "data" / "normalized" / "entities.jsonl.gz"
    if not source.exists():
        raise UsageError(f"{capture.name} has no normalized entities")
    with _atomic(output) as tmp, gzip.open(source, "rb") as src, tmp.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    return output


def credentials_used(capture: Path) -> bool:
    """True if the stored project file lists credentials (FR-EXP-08).

    Such a capture may hold private data of other people.
    """
    text = (
        (capture / "project.yaml").read_text(encoding="utf-8")
        if (capture / "project.yaml").exists()
        else ""
    )
    for line in text.splitlines():
        if line.startswith("credentials:"):
            value = line.split(":", 1)[1].strip()
            return value not in ("", "[]")
    return False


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
