"""`maruvan import` of folders that wparc and ydiskarc wrote (FR-IMP-04, ADR-0061)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

import wordpress_fixture as wp
from maruvan_cli.app import app
from tool_output_fixture import (
    SHORT_LINK,
    jsonl,
    without_lost_media,
    wparc_output,
    write,
    ydiskarc_file,
    ydiskarc_output,
)
from warc_fixture import write_warc


def cli(storage: Path, *args: str | Path) -> tuple[int, Any]:
    call = [*map(str, args), "--json", "--storage", str(storage)]
    result = CliRunner().invoke(app, call)
    return result.exit_code, json.loads(result.stdout)


def project_file(storage: Path, name: str) -> dict[str, Any]:
    path = storage / "collections/default/projects" / name / "project.yaml"
    found: dict[str, Any] = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    return found


def projects(storage: Path) -> set[str]:
    return {path.parent.name for path in storage.glob("collections/*/projects/*/project.yaml")}


def test_fr_imp_04_one_command_imports_a_site(tmp_path: Path) -> None:
    output, storage = without_lost_media(wparc_output(tmp_path / wp.HOST)), tmp_path / "storage"
    write_warc(output / "dump.warc.gz")  # `wparc warc` makes it: the site is not a web archive
    code, document = cli(storage, "import", output)
    assert code == 0, document
    [item] = document["packages"]
    assert (item["state"], item["status"]) == ("imported", "complete")
    assert item["project"]["name"] == "blog-example-test"
    project = project_file(storage, "blog-example-test")
    assert project["title"] == "Городской блог"
    assert project["description"] == (
        "WordPress site imported from the wparc output blog.example.test."
    )
    assert project["target"] == {
        "path": str(output.resolve()),
        "url": f"{wp.PUBLIC}/",
        "type": "export.wparc",
    }
    assert project["strategy"] == {"id": "import.wparc"}
    code, document = cli(storage, "verify", "blog-example-test")
    assert code == 0, document
    code, document = cli(storage, "search", "площадь")
    assert code == 0 and "Фото" in json.dumps(document, ensure_ascii=False)
    code, document = cli(storage, "import", output)
    assert code == 6
    assert "`maruvan run blog-example-test`" in document["packages"][0]["message"]


def test_fr_imp_04_one_command_imports_a_folder_of_yandex_disk(tmp_path: Path) -> None:
    output, storage = ydiskarc_output(tmp_path / "disk"), tmp_path / "storage"
    code, document = cli(storage, "import", output)
    assert code == 0, document
    project = project_file(storage, "arkhiv")
    assert project["title"] == "Архив"
    assert project["target"]["url"] == SHORT_LINK
    assert project["strategy"] == {"id": "import.ydiskarc"}
    write(output / "readme.txt", b"changed")
    code, document = cli(storage, "run", "arkhiv")
    assert code == 5, document


def test_fr_imp_04_every_output_in_a_folder_gets_a_project(tmp_path: Path) -> None:
    work, storage = tmp_path / "work", tmp_path / "storage"
    without_lost_media(wparc_output(work / wp.HOST))
    shutil.copytree(work / wp.HOST, work / "blog.example.test 2022")
    ydiskarc_output(work / "disk")
    ydiskarc_file(work / "order", b"%PDF", name="Приказ.pdf")
    write(work / "unnamed dump/data/wp_v2_tags.jsonl", jsonl([{"id": 1, "name": "x"}]))
    write(work / "notes/readme.txt", b"mine")
    code, document = cli(storage, "import", work)
    assert code == 2, document
    assert projects(storage) == {"blog-example-test", "blog-example-test-2", "arkhiv", "prikaz-pdf"}
    [failed] = [item for item in document["packages"] if item["exit_code"]]
    assert failed["source"].endswith("unnamed dump")
    assert "does not say which site it is of" in failed["message"]


def test_fr_imp_04_a_text_for_people(tmp_path: Path) -> None:
    wparc_output(tmp_path / wp.HOST, files=False)
    storage = str(tmp_path / "storage")
    result = CliRunner().invoke(app, ["import", str(tmp_path / wp.HOST), "--storage", storage])
    assert result.exit_code == 0, result.output
    assert "imported into default/blog-example-test (new project)" in result.stdout
    assert "`wparc getfiles` did not run" in result.output


def test_fr_imp_04_the_path_does_not_name_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "ivan"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    output = ydiskarc_output(home / "Downloads/disk")
    code, document = cli(tmp_path / "storage", "import", output)
    assert code == 0, document
    assert project_file(tmp_path / "storage", "arkhiv")["target"]["path"] == "~/Downloads/disk"


def test_fr_imp_04_a_dry_run_reads_the_folder(tmp_path: Path) -> None:
    ydiskarc_output(tmp_path / "disk")
    code, document = cli(tmp_path / "storage", "import", tmp_path / "disk")
    assert code == 0, document
    code, document = cli(tmp_path / "storage", "run", "arkhiv", "--dry-run")
    assert code == 0, document
    assert document["plan"]["estimate"]["files"] == 4
