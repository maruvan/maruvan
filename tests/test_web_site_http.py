from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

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


# --- FR-CRW-01…05: redirects, requisites, encodings, ignore sets, lazy images ---------------

RULES = "    use_sitemaps: false\n"


def all_urls(capture: Path) -> dict[str, dict[str, Any]]:
    return {data["url"]: data for _, _, data in cdxj(capture)}


def skipped_reasons(capture: Path) -> set[str]:
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    return {item["reason"] for item in manifest["coverage"]["skipped"]}


@pytest.fixture(scope="module")
def rules_capture(tmp_path_factory: pytest.TempPathFactory, base_url: str) -> Path:
    tmp = tmp_path_factory.mktemp("rules")
    result = run(project(tmp, f"{base_url}/crw/", RULES), tmp)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    return result.capture_dir


def other_base(base_url: str) -> str:
    from http_server import Handler

    return f"http://127.0.0.1:{Handler.external_port}"


def test_fr_crw_05_lazy_attributes_are_requisites(rules_capture: Path, base_url: str) -> None:
    seen = all_urls(rules_capture)
    for name in ("lazy.png", "placeholder.gif", "s1.png", "s2.png", "bg.png"):
        assert f"{base_url}/crw/{name}" in seen, name


def test_fr_crw_02_requisites_of_requisites(rules_capture: Path, base_url: str) -> None:
    seen = all_urls(rules_capture)
    other = other_base(base_url)
    # page -> CSS on another host -> @import -> font: three steps
    for url in (f"{other}/crw/fonts.css", f"{other}/crw/face.css", f"{other}/crw/font.woff2"):
        assert url in seen, url
    # a frame in the scope gives its requisites and its links
    assert f"{base_url}/crw/in-frame.png" in seen
    assert f"{base_url}/crw/from-frame" in seen


def test_fr_crw_02_requisites_depth_limit(tmp_path: Path, base_url: str) -> None:
    result = run(
        project(tmp_path, f"{base_url}/crw/", RULES + "    requisites_depth: 2\n"), tmp_path
    )
    assert result.exit_code == 0 and result.capture_dir
    seen = all_urls(result.capture_dir)
    other = other_base(base_url)
    assert f"{other}/crw/face.css" in seen
    assert f"{other}/crw/font.woff2" not in seen
    assert "requisites_depth" in skipped_reasons(result.capture_dir)


def test_fr_crw_03_query_in_document_encoding(rules_capture: Path, base_url: str) -> None:
    seen = all_urls(rules_capture)
    assert f"{base_url}/crw/search?q={quote('привет'.encode('cp1251'))}" in seen
    assert f"{base_url}/crw/search?q={quote('мир'.encode('koi8_r'))}" in seen
    pages = (rules_capture / "data/web/pages/pages.jsonl").read_text(encoding="utf-8")
    titles = {json.loads(line).get("title") for line in pages.splitlines()}
    assert {"Привет", "Мир", "Угадай кодировку"} <= titles


def test_fr_crw_04_ignore_sets(rules_capture: Path, base_url: str) -> None:
    seen = all_urls(rules_capture)
    assert f"{base_url}/crw/files/data.txt" in seen
    assert not [url for url in seen if "?C=" in url]
    assert not [url for url in seen if "wp-login" in url]
    assert {"ignore:nosortedindex", "ignore:global"} <= skipped_reasons(rules_capture)


def test_fr_crw_04_ignore_sets_can_be_turned_off(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    ignore_sets: []\n    max_redirects: 0\n"
    result = run(project(tmp_path, f"{base_url}/crw/", options), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    assert f"{base_url}/crw/files/?C=N;O=D" in all_urls(result.capture_dir)


def test_fr_crw_01_redirect_target_outside_scope(rules_capture: Path, base_url: str) -> None:
    seen = all_urls(rules_capture)
    other = other_base(base_url)
    assert seen[f"{base_url}/crw/away"]["status"] == "302"
    assert seen[f"{other}/crw/far"]["status"] == "200"
    assert f"{other}/crw/far.png" in seen  # requisites of the target are saved
    assert f"{base_url}/crw/only-from-far" not in seen  # its links are not followed


def test_fr_crw_01_redirect_loops_and_chains(rules_capture: Path, base_url: str) -> None:
    seen = all_urls(rules_capture)
    assert seen[f"{base_url}/crw/loop"]["status"] == "302"
    chain = [url for url in seen if "/crw/chain?" in url]
    assert len(chain) == 21  # the link and 20 redirects (max_redirects)
    assert "max_redirects" in skipped_reasons(rules_capture)


def test_fr_crw_01_seed_redirect_extends_scope(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/crw/move", RULES), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    seen = all_urls(result.capture_dir)
    other = other_base(base_url)
    assert seen[f"{base_url}/crw/move"]["status"] == "301"
    assert f"{other}/crw/" in seen
    assert f"{other}/crw/cp1251" in seen  # a link on the new host is in the scope
    assert "ignore:global" in skipped_reasons(result.capture_dir)  # {seed_host} follows


def test_fr_crw_options_are_validated() -> None:
    from pydantic import ValidationError

    from maruvan_strategies.web_site_http import WebSiteHttpOptions

    with pytest.raises(ValidationError):
        WebSiteHttpOptions.model_validate({"ignore_sets": ["no-such-set"]})
    with pytest.raises(ValidationError):
        WebSiteHttpOptions.model_validate({"remote_encoding": "no-such-encoding"})
    assert WebSiteHttpOptions.model_validate({"remote_encoding": "windows-1251"})
