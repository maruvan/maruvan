"""`maruvan import` of WARC and WACZ files, and what the other commands make of such a capture
(FR-IMP-02, ADR-0059)."""

from __future__ import annotations

import gzip
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.events import Emitter
from maruvan_core.export import export_capture, personal_data_reasons
from maruvan_core.runner import RunRequest, run_project
from warc_fixture import SITE, Warc, write_wacz, write_warc


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def cli(storage: Path, *args: str) -> tuple[int, Any]:
    result = CliRunner().invoke(app, [*args, "--json", "--storage", str(storage)])
    return result.exit_code, json.loads(result.stdout)


def import_one(storage: Path, path: Path, code: int = 0) -> dict[str, Any]:
    found, document = cli(storage, "import", str(path))
    assert found == code, document
    [item] = document["packages"]
    assert item["exit_code"] == code
    return dict(item)


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def project_file(storage: Path, name: str) -> dict[str, Any]:
    path = storage / "collections/default/projects" / name / "project.yaml"
    found: dict[str, Any] = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    return found


def test_fr_imp_02_one_command_makes_the_project_and_the_capture(tmp_path: Path) -> None:
    write_wacz(tmp_path / "Lake 2019.wacz")
    storage = tmp_path / "storage"
    item = import_one(storage, tmp_path / "Lake 2019.wacz")
    assert (item["state"], item["status"]) == ("imported", "complete")
    assert item["project"]["name"] == "lake-2019" and item["project"]["new"] is True
    assert Path(item["capture"], "maruvan.json").is_file()
    assert item["bytes"] > 0
    project = project_file(storage, "lake-2019")
    assert project["title"] == "Herons of the lake"
    assert project["target"] == {
        "path": str((tmp_path / "Lake 2019.wacz").resolve()),
        "url": f"{SITE}/a",
        "type": "export.warc",
    }
    assert project["strategy"] == {"id": "import.warc"}
    code, document = cli(storage, "verify", "lake-2019")
    assert code == 0, document
    code, document = cli(storage, "search", "shown")
    assert code == 0
    assert "Title of the browser" in json.dumps(document)


def test_fr_imp_02_the_same_name_is_a_conflict(tmp_path: Path) -> None:
    write_warc(tmp_path / "site.warc.gz")
    storage = tmp_path / "storage"
    import_one(storage, tmp_path / "site.warc.gz")
    item = import_one(storage, tmp_path / "site.warc.gz", 6)
    assert item["state"] == "failed" and "`maruvan run site`" in item["message"]
    code, document = cli(storage, "run", "site")
    assert code == 0, document
    assert len(list((storage / "collections/default/projects/site/captures").iterdir())) == 2


def test_fr_imp_02_a_folder_and_a_text_for_people(tmp_path: Path) -> None:
    folder = tmp_path / "crawl"
    folder.mkdir()
    write_warc(folder / "1.warc.gz")
    (folder / "old.arc.gz").write_bytes(b"x")
    result = CliRunner().invoke(
        app, ["import", str(folder), "--storage", str(tmp_path / "storage")]
    )
    assert result.exit_code == 3, result.output
    assert "imported into default/crawl (new project)" in result.stdout
    assert "partial: 2 pages" in result.stderr
    assert "old.arc.gz is not read" in result.stderr
    project = project_file(tmp_path / "storage", "crawl")
    assert project["title"] == "crawl"
    assert project["target"]["url"] == f"{SITE}/"  # its first page


def test_fr_imp_02_nothing_is_made_for_what_cannot_be_read(tmp_path: Path) -> None:
    (tmp_path / "old.arc.gz").write_bytes(b"x")
    (tmp_path / "empty.warc").write_bytes(b"")
    (tmp_path / "broken.wacz").write_bytes(b"PK")
    storage = tmp_path / "storage"
    for name, code in {"old.arc.gz": 2, "empty.warc": 5, "broken.wacz": 5, "no.wacz": 2}.items():
        assert import_one(storage, tmp_path / name, code)["state"] == "failed"
    assert not list(storage.rglob("project.yaml"))


def test_fr_imp_02_the_path_does_not_name_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "ivan"
    (home / "Downloads").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    secret = {"url": f"{SITE}/?token=abcdef123456", "ts": "2019-05-04T10:00:00Z"}
    write_wacz(home / "Downloads/site.wacz", package={"mainPageUrl": secret["url"]})
    item = import_one(tmp_path / "storage", home / "Downloads/site.wacz")
    project = project_file(tmp_path / "storage", "site")
    # an address with a key in it does not go into the project file either
    assert project["target"] == {"path": "~/Downloads/site.wacz", "type": "export.warc"}
    manifest = Path(item["capture"], "maruvan.json").read_text(encoding="utf-8")
    assert "ivan" not in json.dumps(json.loads(manifest)["project"])
    code, document = cli(tmp_path / "storage", "cite", "site")
    assert code == 0 and document["citations"][0]["url"] is None  # a path is no address


def test_fr_cli_10_an_imported_archive_is_cited_with_the_days_of_its_records(
    tmp_path: Path,
) -> None:
    write_warc(tmp_path / "site.warc.gz")
    storage = tmp_path / "storage"
    import_one(storage, tmp_path / "site.warc.gz")
    code, document = cli(storage, "cite", "site")
    assert code == 0
    [item] = document["citations"]
    assert "Recorded 2019-05-04 to 2020-06-01, imported on 20" in item["text"]
    assert "urldate = {2020-06-01}" in item["bibtex"]
    assert item["csl"]["accessed"] == {"date-parts": [[2020, 6, 1]]}


def test_fr_exp_08_logins_of_another_program_are_told_before_an_export(tmp_path: Path) -> None:
    def fill(warc: Warc) -> Warc:
        warc.request("/", headers=[("Cookie", "sid=1")], answer=warc.response("/", "<title>In"))
        return warc

    write_warc(tmp_path / "in.warc.gz", fill)
    write_warc(tmp_path / "out.warc.gz")
    storage = tmp_path / "storage"
    found = {
        name: personal_data_reasons(
            Path(import_one(storage, tmp_path / f"{name}.warc.gz")["capture"])
        )
        for name in ("in", "out")
    }
    assert found == {"in": ["credentials"], "out": []}


def test_fr_imp_02_a_site_that_maruvan_exported_comes_back(tmp_path: Path, base_url: str) -> None:
    project = tmp_path / "crawl.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: crawl\ntitle: A site\ndescription: Its pages.\n'
        f"target:\n  url: {base_url}/site/\nnetwork:\n  per_host_rps: 1000\n"
        "strategy:\n  id: web.site.http\n  options:\n    max_query_variants: 2\n",
        encoding="utf-8",
    )
    storage = tmp_path / "storage"
    crawled = run_project(
        RunRequest(path=project, storage_root=storage, events=Emitter(None), http_backoff=0)
    )
    assert crawled.exit_code == 0 and crawled.capture_dir is not None, crawled.message
    wacz = export_capture(crawled.capture_dir, "wacz", tmp_path / "back.wacz")
    item = import_one(storage, wacz)
    before, after = (
        {
            (one["kind"], one["url"]): (one["title"], one["text"], one.get("file"))
            for one in entities(Path(folder))
        }
        for folder in (crawled.capture_dir, item["capture"])
    )
    assert len(before) > 3
    assert after == before

    again = export_capture(Path(item["capture"]), "wacz", tmp_path / "again.wacz")
    with zipfile.ZipFile(wacz) as one, zipfile.ZipFile(again) as two:
        name = "indexes/index.cdxj"
        assert two.read(name) == one.read(name)
