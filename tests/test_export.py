from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

import bagit
import pytest
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

import maruvan_schemas
from http_server import serve
from maruvan_cli.app import app
from maruvan_core.runner import RunRequest, run_project

runner = CliRunner()
WACZ = shutil.which("wacz", path=str(Path(sys.executable).parent)) or "wacz"


@pytest.fixture(scope="module")
def crawled(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, Path]]:
    tmp = tmp_path_factory.mktemp("export")
    with serve() as url:
        project = tmp / "site.yaml"
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: export-site\ntitle: Export site\n'
            f"description: Export test.\ntarget:\n  url: {url}/site/\n"
            "network:\n  per_host_rps: 1000\nstrategy:\n  id: web.site.http\n"
            "  options:\n    max_query_variants: 2\n",
            encoding="utf-8",
        )
        storage = tmp / "storage"
        result = run_project(RunRequest(path=project, storage_root=storage, http_backoff=0))
        assert result.exit_code == 0 and result.capture_dir
        yield storage, result.capture_dir


def invoke(*args: str) -> tuple[int, str]:
    result = runner.invoke(app, list(args))
    return result.exit_code, result.stdout


def test_export_wacz_passes_py_wacz_validate(crawled: tuple[Path, Path], tmp_path: Path) -> None:
    storage, _ = crawled
    out = tmp_path / "site.wacz"
    code, stdout = invoke(
        "export",
        "export-site",
        "--format",
        "wacz",
        "-o",
        str(out),
        "--storage",
        str(storage),
        "--json",
    )
    assert code == 0, stdout
    with zipfile.ZipFile(out) as archive:
        infos = {i.filename: i for i in archive.infolist()}
    assert "datapackage.json" in infos and "pages/pages.jsonl" in infos
    stored = [i for name, i in infos.items() if name.startswith(("archive/", "indexes/"))]
    assert stored and all(i.compress_type == zipfile.ZIP_STORED for i in stored)
    if sys.platform == "win32":
        # py-wacz 0.6 check_file_paths splits extracted paths on "/" and so reports every
        # file of any WACZ as "not listed in the datapackage" on Windows
        pytest.skip("py-wacz validate does not work on Windows")
    check = subprocess.run(
        [WACZ, "validate", "-f", str(out)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_export_bagit_zip_is_a_valid_bag(crawled: tuple[Path, Path], tmp_path: Path) -> None:
    storage, capture = crawled
    capture_id = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))["capture_id"]
    out = tmp_path / "bag.zip"
    code, _ = invoke(
        "export", capture_id, "--format", "bagit", "-o", str(out), "--storage", str(storage)
    )
    assert code == 0
    with zipfile.ZipFile(out) as archive:
        archive.extractall(tmp_path / "unzipped")
    [top] = list((tmp_path / "unzipped").iterdir())
    assert top.name == capture.name
    bagit.Bag(str(top)).validate()


def test_export_jsonl_entities(crawled: tuple[Path, Path], tmp_path: Path) -> None:
    _, capture = crawled
    out = tmp_path / "entities.jsonl"
    code, _ = invoke("export", str(capture), "--format", "jsonl", "-o", str(out))
    assert code == 0
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines
    for line in lines:
        validator.validate(json.loads(line))


def test_captures_list_and_show(crawled: tuple[Path, Path]) -> None:
    storage, _ = crawled
    code, stdout = invoke("captures", "list", "export-site", "--storage", str(storage), "--json")
    assert code == 0
    [item] = json.loads(stdout)
    assert item["status"] == "complete" and item["strategy"] == "web.site.http" and item["has_web"]
    code, stdout = invoke(
        "captures", "show", item["capture_id"], "--storage", str(storage), "--json"
    )
    assert code == 0 and json.loads(stdout)["capture_id"] == item["capture_id"]


def test_export_errors(crawled: tuple[Path, Path], tmp_path: Path) -> None:
    storage, _ = crawled
    assert invoke("export", "no-such-project", "--storage", str(storage))[0] == 2
    assert invoke("export", "export-site", "--format", "pdf", "--storage", str(storage))[0] == 2


def test_wacz_needs_web_part(tmp_path: Path) -> None:
    with serve() as url:
        project = tmp_path / "file.yaml"
        project.write_text(
            'maruvan: "1.0"\nkind: project\nname: a-file\ntitle: File\ndescription: File.\n'
            f"target:\n  url: {url}/file.bin\nstrategy:\n  id: file.http\n",
            encoding="utf-8",
        )
        result = run_project(RunRequest(path=project, storage_root=tmp_path / "s", http_backoff=0))
    assert result.capture_dir
    code, _ = invoke(
        "export", str(result.capture_dir), "--format", "wacz", "-o", str(tmp_path / "x.wacz")
    )
    assert code == 2
