"""`maruvan import` of mirrors that HTTrack and wget saved (FR-IMP-07, ADR-0065)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from typer.testing import CliRunner

from maruvan_cli.app import app
from mirror_fixture import HOST, SITE, WGET, httrack_mirror, write_files
from tool_output_fixture import without_lost_media, wparc_output
from warc_fixture import write_warc


def cli(storage: Path, *args: str | Path) -> tuple[int, Any]:
    result = CliRunner().invoke(app, [*map(str, args), "--json", "--storage", str(storage)])
    return result.exit_code, json.loads(result.stdout)


def project_file(storage: Path, name: str) -> dict[str, Any]:
    path = storage / "collections/default/projects" / name / "project.yaml"
    found: dict[str, Any] = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    return found


def test_fr_imp_07_one_command_imports_a_mirror_of_httrack(tmp_path: Path) -> None:
    mirror, storage = httrack_mirror(tmp_path / "herons"), tmp_path / "storage"
    write_warc(mirror / HOST / "crawl.warc.gz")  # a file of the site, and nothing more
    code, document = cli(storage, "import", mirror)
    assert code == 0, document
    [item] = document["packages"]
    assert (item["state"], item["status"], item["project"]["name"]) == (
        "imported",
        "complete",
        "example-org",
    )
    assert any("could not save: 2 of 8" in line for line in item["warnings"]), item
    project = project_file(storage, "example-org")
    assert project["title"] == "Главная"
    assert project["description"] == "Website imported from the HTTrack mirror herons."
    assert project["target"] == {
        "path": str(mirror.resolve()),
        "url": f"{SITE}/",
        "type": "export.mirror",
    }
    assert project["strategy"] == {"id": "import.mirror"}
    for command in (("verify", "example-org"), ("run", "example-org")):
        code, document = cli(storage, *command)
        assert code == 0, document
    code, document = cli(storage, "search", "цапли")
    assert code == 0 and f"{SITE}/" in json.dumps(document, ensure_ascii=False)
    code, document = cli(storage, "import", mirror)
    assert code == 6


def test_fr_imp_07_every_mirror_of_a_folder_gets_a_project(tmp_path: Path) -> None:
    for name in ("one.org", "two.org"):
        mirror = httrack_mirror(tmp_path / "mirrors" / name)
        with zipfile.ZipFile(mirror / HOST / "data.zip", "w") as archive:
            archive.writestr("a.csv", "1")
    without_lost_media(wparc_output(tmp_path / "mirrors" / "blog.example.test"))
    code, document = cli(tmp_path / "storage", "import", tmp_path / "mirrors")
    assert code == 0, document
    assert [item["project"]["name"] for item in document["packages"]] == [
        "blog-example-test",
        "example-org",
        "example-org-2",
    ]


def test_fr_imp_07_a_mirror_of_wget_is_known_by_its_folders(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    web = write_files(tmp_path / "web", WGET)
    write_warc(web / HOST / "crawl.warc.gz")
    code, document = cli(storage, "import", web)
    assert code == 0, document
    project = project_file(storage, "example-org")
    assert (project["title"], project["target"]["url"]) == ("Herons", f"http://{HOST}/")
    assert project["strategy"] == {"id": "import.mirror"}
    # `wget --warc-file` has the answers of the server too: they are worth more than the files
    write_warc(web / "site.warc.gz")
    code, document = cli(storage, "import", web)
    assert code == 0, document
    [item] = document["packages"]
    assert project_file(storage, item["project"]["name"])["strategy"]["id"] == "import.warc"


def test_fr_imp_07_a_folder_with_anything_else_is_no_mirror(tmp_path: Path) -> None:
    write_files(tmp_path / "web", {f"{HOST}/index.html": b"<title>x", "photos/a.html": b"x"})
    write_files(tmp_path / "words", {f"{HOST}/notes.txt": b"x"})
    for name in ("web", "words"):
        code, document = cli(tmp_path / "storage", "import", tmp_path / name)
        assert code != 0, document
        assert document["packages"][0]["state"] == "failed"
