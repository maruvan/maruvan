from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from http_server import serve
from maruvan_core.package import sha256_file
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.web import surt

FAST = "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project(
    tmp_path: Path, url: str, options: str = "", network: str = FAST, strategy: bool = True
) -> Path:
    path = tmp_path / "site.yaml"
    text = (
        'maruvan: "1.0"\nkind: project\nname: test-site\ntitle: Test site\n'
        f"description: Crawl test.\ntarget:\n  url: {url}\n" + network
    )
    if strategy:
        text += "strategy:\n  id: web.site.http\n" + (f"  options:\n{options}" if options else "")
    path.write_text(text, encoding="utf-8")
    return path


def run(path: Path, tmp_path: Path, **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0, **kwargs)
    )


def cdxj(capture: Path) -> list[tuple[str, str, dict[str, Any]]]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    rows = []
    for line in lines:
        key, ts, data = line.split(" ", 2)
        rows.append((key, ts, json.loads(data)))
    return rows


def urls(capture: Path) -> dict[str, dict[str, Any]]:
    return {data["url"].split("://", 1)[1].split("/", 1)[1]: data for _, _, data in cdxj(capture)}


def test_full_crawl(tmp_path: Path, base_url: str) -> None:
    result = run(
        project(tmp_path, f"{base_url}/site/", "    max_query_variants: 3\n    concurrency: 2\n"),
        tmp_path,
    )
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["environment"]["robots_policy"] == "pages"

    seen = urls(capture)
    for path in [f"site/page{i}" for i in range(1, 6)] + [
        "site/",
        "site/from-sitemap",
        "site/style.css",
        "site/extra.css",
        "site/img/bg.png",
        "site/img/logo.png",
        "site/img/logo2.png",
        "site/private/pixel.png",
        "ext/lib.js",
        "robots.txt",
        "sitemap.xml",
        "site/redirect",
        "site/missing",
        "site/dup1",
        "site/dup2",
    ]:
        assert path in seen, path
    assert "site/private/secret" not in seen  # robots.txt: pages are respected
    assert seen["site/redirect"]["status"] == "301"
    assert seen["site/missing"]["status"] == "404"
    assert {seen["site/dup1"]["mime"], seen["site/dup2"]["mime"]} == {"text/html", "warc/revisit"}
    days = [p for p in seen if p.startswith("site/calendar")]
    assert len(days) == 3  # trap guard: max_query_variants

    base_netloc = base_url.split("://", 1)[1]
    external = [d for _, _, d in cdxj(capture) if base_netloc not in d["url"]]
    assert [d["url"].rsplit("/", 1)[-1] for d in external] == ["lib.js"]

    coverage = manifest["coverage"]
    reasons = {item["reason"] for item in coverage["skipped"]}
    assert {"robots.txt", "trap:query_variants"} <= reasons
    assert not [d for _, _, d in cdxj(capture) if d["url"].startswith("http://127.0.0.1:9/")]
    # two failures mark the host dead; requests already in flight (concurrency 2) may add one
    assert 2 <= manifest["stats"]["errors"] <= 3
    skipped_dead = {i["reason"]: i["count"] for i in coverage["skipped"]}.get("host_unreachable", 0)
    assert skipped_dead + manifest["stats"]["errors"] == 5


def test_index_offsets_point_to_records(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/", "    max_query_variants: 2\n"), tmp_path)
    assert result.capture_dir
    archive = result.capture_dir / "data/web/archive"
    for key, ts, data in cdxj(result.capture_dir):
        assert key == surt(data["url"])
        assert len(ts) == 14
        with (archive / data["filename"]).open("rb") as fh:
            fh.seek(int(data["offset"]))
            record = next(iter(ArchiveIterator(fh)))
            assert record.rec_headers.get_header("WARC-Target-URI") == data["url"]
            assert record.rec_type in ("response", "revisit")


def test_wacz_layout(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/", "    max_query_variants: 2\n"), tmp_path)
    assert result.capture_dir
    web = result.capture_dir / "data/web"
    pages = [
        json.loads(line)
        for line in (web / "pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert pages[0]["format"] == "json-pages-1.0"
    titles = {p.get("title") for p in pages[1:]}
    assert {"Test site", "Page 1", "From sitemap"} <= titles
    assert all("url" in p and p["ts"].endswith("Z") for p in pages[1:])
    package = json.loads((web / "datapackage.json").read_text(encoding="utf-8"))
    assert package["profile"] == "data-package" and package["wacz_version"] == "1.1.1"
    assert package["mainPageUrl"].endswith("/site/")
    for resource in package["resources"]:
        assert resource["hash"] == "sha256:" + sha256_file(web / resource["path"])
    digest = json.loads((web / "datapackage-digest.json").read_text(encoding="utf-8"))
    assert digest["hash"] == "sha256:" + sha256_file(web / "datapackage.json")

    with gzip.open(
        result.capture_dir / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8"
    ) as fh:
        entities = [json.loads(line) for line in fh]
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in entities:
        validator.validate(entity)
    home = next(e for e in entities if e["url"].endswith("/site/"))
    assert home["lang"] == "ru" and "Главная страница" in home["text"]


def test_scope_page(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/page1", "    scope: page\n"), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    seen = urls(result.capture_dir)
    assert "site/page1" in seen and "site/style.css" in seen and "site/img/bg.png" in seen
    assert "site/page2" not in seen and "site/from-sitemap" not in seen


def test_max_pages_gives_partial(tmp_path: Path, base_url: str) -> None:
    result = run(
        project(tmp_path, f"{base_url}/site/", "    max_pages: 3\n    concurrency: 1\n"), tmp_path
    )
    assert result.exit_code == 3
    assert result.manifest and result.manifest["status"] == "partial"
    assert result.manifest["coverage"]["stopped_by"] == "max_pages"
    assert result.message and "max_pages" in result.message


def test_disallowed_seed_needs_confirmation(tmp_path: Path, base_url: str) -> None:
    url = f"{base_url}/site/private/secret"
    assert run(project(tmp_path, url), tmp_path).exit_code == 2
    allowed = run(
        project(tmp_path, url, "    save_disallowed_seeds: true\n    scope: page\n"), tmp_path
    )
    assert allowed.exit_code == 0


def test_robots_policy_all_skips_requisites(tmp_path: Path, base_url: str) -> None:
    network = "network:\n  robots_policy: all\n  per_host_rps: 1000\n"
    result = run(
        project(tmp_path, f"{base_url}/site/", "    max_query_variants: 1\n", network=network),
        tmp_path,
    )
    assert result.exit_code == 0 and result.capture_dir
    assert "site/private/pixel.png" not in urls(result.capture_dir)


def test_dry_run_uses_sitemap(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/"), tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan
    assert result.plan["estimate"]["pages"] == 2
    assert result.plan["scope"] == "host"
    assert not (tmp_path / "storage").exists()


def test_detection_picks_crawl_for_website(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/", strategy=False), tmp_path, dry_run=True)
    assert result.exit_code == 0, result.message
    assert result.plan and result.plan["strategy"] == "web.site.http"
