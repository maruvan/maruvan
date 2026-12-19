"""Citation lines of captures (FR-CLI-10): text, BibTeX and CSL-JSON."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.events import Emitter
from maruvan_core.runner import RunRequest, run_project

FIXTURE = Path(__file__).parent / "fixtures" / "manifest-example.json"
CAPTURE_ID = "cap_01JDX0A1B2C3D4E5F6G7H8J9KM"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def capture(tmp_path: Path, name: str = "capture", **changes: Any) -> Path:
    """A capture folder with the example manifest, changed as asked."""
    manifest = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for key, value in changes.items():
        section, _, field = key.partition("__")
        if field:
            if value is None:
                manifest[section].pop(field, None)
            else:
                manifest[section][field] = value
        else:
            manifest[section] = value
    folder = tmp_path / name
    folder.mkdir()
    (folder / "maruvan.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return folder


def cite(*args: str) -> Any:
    return CliRunner().invoke(app, ["cite", *args])


def sha256(folder: Path) -> str:
    return hashlib.sha256((folder / "maruvan.json").read_bytes()).hexdigest()


def test_fr_cli_10_text_line(tmp_path: Path) -> None:
    folder = capture(tmp_path)
    result = cite(str(folder))
    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "Блог Example: архив записей. https://example.org/. "
        "Archived by Проект «Блоги региона» on 2026-11-27 10:00 UTC with Maruvan 0.1.0. "
        f"Capture {CAPTURE_ID}, maruvan.json sha256 {sha256(folder)}.\n"
    )


def test_fr_cli_10_bibtex_entry(tmp_path: Path) -> None:
    folder = capture(
        tmp_path,
        project__title="Reports & data: 100% of #1_files {draft}",
        project__canonical_url="https://example.org/a%20b#{x}",
    )
    result = cite(str(folder), "--format", "bibtex")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == f"@misc{{{CAPTURE_ID},"
    assert lines[1] == r"  title = {{Reports \& data: 100\% of \#1\_files \{draft\}}},"
    assert lines[2] == r"  howpublished = {\url{https://example.org/a\%20b\#\%7Bx\%7D}},"
    assert lines[3] == "  url = {https://example.org/a%20b#%7Bx%7D},"
    assert lines[4:6] == ["  urldate = {2026-11-27},", "  year = {2026},"]
    assert lines[6].startswith("  note = {Archived by Проект «Блоги региона» on 2026-11-27")
    assert lines[6].endswith(
        rf"Capture cap\_01JDX0A1B2C3D4E5F6G7H8J9KM, maruvan.json sha256 {sha256(folder)}}},"
    )
    assert lines[7] == "}"
    unescaped = result.stdout.replace(r"\{", "").replace(r"\}", "")
    assert unescaped.count("{") == unescaped.count("}")  # braces of the entry are balanced


def test_fr_cli_10_csl_json(tmp_path: Path) -> None:
    folder = capture(tmp_path)
    result = cite(str(folder), "--format", "csl-json")
    assert result.exit_code == 0, result.output
    [item] = json.loads(result.stdout)
    assert item == {
        "id": CAPTURE_ID,
        "type": "webpage",
        "title": "Блог Example: архив записей",
        "URL": "https://example.org/",
        "accessed": {"date-parts": [[2026, 11, 27]]},
        "archive": "Проект «Блоги региона»",
        "archive_location": CAPTURE_ID,
        "note": (
            "Archived by Проект «Блоги региона» on 2026-11-27 10:00 UTC with Maruvan 0.1.0. "
            f"Capture {CAPTURE_ID}, maruvan.json sha256 {sha256(folder)}"
        ),
    }


def test_fr_cli_10_several_captures(tmp_path: Path) -> None:
    first = capture(tmp_path, "one")
    second = capture(tmp_path, "two", capture_id="cap_01JDX0A1B2C3D4E5F6G7H8J9KN")
    text = cite(str(first), str(second))
    assert text.exit_code == 0 and len(text.stdout.splitlines()) == 2
    bibtex = cite(str(first), str(second), "--format", "bibtex")
    assert bibtex.stdout.count("@misc{") == 2 and "}\n\n@misc{" in bibtex.stdout
    csl = json.loads(cite(str(first), str(second), "--format", "csl-json").stdout)
    assert [item["id"] for item in csl] == [CAPTURE_ID, "cap_01JDX0A1B2C3D4E5F6G7H8J9KN"]


def test_fr_cli_10_without_address_operator_or_completion(tmp_path: Path) -> None:
    """A local import has no URL; no operator; a partial capture says so."""
    folder = capture(
        tmp_path,
        project__canonical_url=None,
        project__input_url=None,
        operator={},
        status="partial",
    )
    text = cite(str(folder)).stdout
    assert text.startswith(
        "Блог Example: архив записей. Archived on 2026-11-27 10:00 UTC with Maruvan 0.1.0 "
        "(partial capture). Capture "
    )
    [item] = json.loads(cite(str(folder), "--format", "csl-json").stdout)
    assert item["type"] == "document" and "URL" not in item and "archive" not in item
    assert "howpublished" not in cite(str(folder), "--format", "bibtex").stdout


def test_fr_cli_10_json_document(tmp_path: Path) -> None:
    folder = capture(tmp_path)
    result = cite(str(folder), "--json")
    assert result.exit_code == 0, result.output
    [entry] = json.loads(result.stdout)["citations"]
    assert entry["capture_id"] == CAPTURE_ID
    assert entry["path"] == str(folder.resolve())
    assert entry["url"] == "https://example.org/"
    assert entry["captured_at"] == "2026-11-27T10:00:05Z"
    assert entry["status"] == "complete"
    assert entry["manifest_sha256"] == sha256(folder)
    assert entry["text"].startswith("Блог Example")
    assert entry["bibtex"].startswith(f"@misc{{{CAPTURE_ID},")
    assert entry["csl"]["id"] == CAPTURE_ID


def test_fr_cli_10_errors(tmp_path: Path) -> None:
    folder = capture(tmp_path)
    wrong = cite(str(folder), "--format", "apa")
    assert wrong.exit_code == 2 and "use text, bibtex, csl-json" in wrong.stderr
    missing = cite("cap_01JDX0000000000000000000000", "--storage", str(tmp_path / "s"))
    assert missing.exit_code == 2 and "not found" in missing.stderr
    as_json = cite("cap_01JDX0000000000000000000000", "--storage", str(tmp_path), "--json")
    assert as_json.exit_code == 2 and "not found" in json.loads(as_json.stdout)["error"]


def test_fr_cli_10_a_real_capture_by_id(tmp_path: Path, base_url: str) -> None:
    project = tmp_path / "report.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\n'
        "description: A file on the site.\n"
        f"target:\n  url: {base_url}/file.bin\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    storage = tmp_path / "storage"
    result = run_project(RunRequest(path=project, storage_root=storage, events=Emitter(None)))
    assert result.exit_code == 0 and result.capture_dir and result.manifest
    capture_id = result.manifest["capture_id"]
    by_id = cite(capture_id, "--storage", str(storage))
    assert by_id.exit_code == 0, by_id.output
    assert by_id.stdout.startswith(f"Annual report. {base_url}/file.bin. Archived on ")
    assert f"Capture {capture_id}, maruvan.json sha256 {sha256(result.capture_dir)}." in (
        by_id.stdout
    )
    by_project = cite("report", "--storage", str(storage))
    assert by_project.stdout == by_id.stdout  # the latest capture of the project
