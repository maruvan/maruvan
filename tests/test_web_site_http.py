from __future__ import annotations

import asyncio
import gzip
import json
import re
import socket
import ssl
import threading
from collections import Counter
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import bagit
import pytest
import trustme
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from app_site import AppSite
from crawl_site import CrawlSite
from http_server import Handler, serve
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.pacing import HostPacer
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
        project(
            tmp_path,
            f"{base_url}/site/",
            # the calendar trap is left to max_query_variants here (FR-CRW-13 is tested apart)
            "    max_query_variants: 3\n    concurrency: 2\n    dupe_detection: false\n",
        ),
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
    path = project(tmp_path, f"{base_url}/site/", strategy=False)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("/site/\n", "/site/\n  scope: site\n", 1), encoding="utf-8")
    # the browser can do it too, so the user chooses (FR-STR-03)
    asked = run(path, tmp_path, dry_run=True)
    assert asked.exit_code == ExitCode.USAGE
    assert "web.site.http (recommended), web.site.browser" in (asked.message or "")
    result = run(path, tmp_path, dry_run=True, policy="recommended")
    assert result.exit_code == 0, result.message
    assert result.plan and result.plan["strategy"] == "web.site.http"


def test_fr_str_03_a_project_goes_on_with_the_strategy_it_has(
    tmp_path: Path, base_url: str
) -> None:
    """A file that names no strategy ran before a second one could save its site."""
    path = project(tmp_path, f"{base_url}/site/", strategy=False)
    first = run(path, tmp_path, policy="recommended")
    assert first.exit_code == 0 and first.project_dir, first.message
    chosen = f"\nstrategy:\n  id: {first.manifest['strategy']['id']}\n"  # type: ignore[index]
    stored = first.project_dir / "project.yaml"
    assert chosen in stored.read_text(encoding="utf-8")
    assert "strategy" not in path.read_text(encoding="utf-8")
    before = stored.read_bytes()
    for options in ({"dry_run": True}, {}):
        again = run(path, tmp_path, **options)
        assert again.exit_code == 0, again.message
    assert stored.read_bytes() == before
    # another address is another choice
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("/site/\n", "/site/other\n", 1), encoding="utf-8")
    assert run(path, tmp_path, dry_run=True).exit_code == ExitCode.USAGE


def test_fr_str_03_a_page_needs_a_choice(tmp_path: Path, base_url: str) -> None:
    # a deep link is a page first: the HTTP crawl and the browser both apply to it
    result = run(project(tmp_path, f"{base_url}/site/", strategy=False), tmp_path, dry_run=True)
    assert result.exit_code == ExitCode.USAGE
    assert "web.page.browser" in (result.message or "")
    assert "web.site.http" in (result.message or "")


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


def test_fr_crw_04_a_known_link_is_not_checked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page repeats the menu of its site: its links cost the checks once."""
    from maruvan_strategies.ignoresets import IgnoreRules

    asked: list[str] = []
    match = IgnoreRules.match

    def counted(self: IgnoreRules, url: str) -> str | None:
        asked.append(url)
        return match(self, url)

    monkeypatch.setattr(IgnoreRules, "match", counted)
    with CrawlSite(2, 4, 4) as site:
        result = run(project(tmp_path, f"{site.url}/", RULES), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    assert len(asked) > 20
    assert [url for url, times in Counter(asked).items() if times > 1] == []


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


# --- S 0.1 items of the wpull and grab-site analysis ----------------------------------------


def warc_responses(capture: Path) -> dict[str, Any]:
    records = {}
    for warc in sorted((capture / "data/web/archive").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                if record.rec_type in ("response", "revisit"):
                    records[record.rec_headers.get_header("WARC-Target-URI")] = record.rec_headers
    return records


def tsv(path: Path) -> list[dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t")
    return [dict(zip(header, line.split("\t"), strict=True)) for line in lines[1:]]


def page_titles(capture: Path) -> dict[str, Any]:
    lines = (capture / "data/web/pages/pages.jsonl").read_text(encoding="utf-8").splitlines()
    return {page["url"]: page for page in map(json.loads, lines[1:])}


def test_fr_crw_10_logs_in_wacz(rules_capture: Path, base_url: str) -> None:
    logs = rules_capture / "data/web/logs"
    crawl = tsv(logs / "crawl.log.tsv")
    home = next(row for row in crawl if row["url"] == f"{base_url}/crw/")
    assert home["status"] == "200" and home["kind"] == "page" and home["mime"] == "text/html"
    assert home["ip"] == "127.0.0.1"  # FR-REC-01
    reasons = {row["reason"] for row in tsv(logs / "skipped.tsv")}
    assert {"out_of_scope", "ignore:nosortedindex", "ignore:global", "max_redirects"} <= reasons
    package = json.loads((rules_capture / "data/web/datapackage.json").read_text(encoding="utf-8"))
    paths = {resource["path"] for resource in package["resources"]}
    assert {"logs/crawl.log.tsv", "logs/skipped.tsv"} <= paths
    manifest = json.loads((rules_capture / "maruvan.json").read_text(encoding="utf-8"))
    roles = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert roles["data/web/logs/skipped.tsv"] == "log"


def test_fr_rec_01_ip_address_and_compressed_bodies(rules_capture: Path, base_url: str) -> None:
    records = warc_responses(rules_capture)
    assert records[f"{base_url}/crw/"].get_header("WARC-IP-Address") == "127.0.0.1"
    # a gzip body is stored as received and still parsed for links
    assert f"{base_url}/crw/gz-child" in records


def test_fr_rec_02_secret_url_parameters_are_masked(tmp_path: Path, base_url: str) -> None:
    """FR-REC-02, FR-AUTH-04: a secret URL parameter is in no file of the capture, no event."""
    secret = "SECRET4242"
    events: list[dict[str, Any]] = []
    # without sitemaps /site/ is found only through links of the start page, so the start
    # page is parsed first and is the "via" of the links it shares with /site/: the
    # skipped log keeps the first discovery, and /site/ from the sitemap used to race it
    options = "    max_query_variants: 3\n    use_sitemaps: false\n"
    result = run(
        project(tmp_path, f"{base_url}/site/?token={secret}", options),
        tmp_path,
        events=Emitter(events.append),
    )
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None
    checked = 0
    for path in (capture / "data").rglob("*"):
        if not path.is_file():
            continue
        raw = path.read_bytes()
        content = gzip.decompress(raw) if path.name.endswith(".gz") else raw  # all members
        assert secret.encode() not in content, path
        checked += 1
    assert checked >= 8
    assert events
    assert secret not in json.dumps(events, ensure_ascii=False)
    # the URL is still there, masked as in WARC-Target-URI
    shown = f"{base_url}/site/?token=<masked>"
    assert shown in warc_responses(capture)
    assert any(data["url"] == shown for _, _, data in cdxj(capture))
    assert shown in page_titles(capture)
    web = capture / "data/web"
    datapackage = json.loads((web / "datapackage.json").read_text(encoding="utf-8"))
    assert datapackage["mainPageUrl"] == shown
    assert "mainPageDate" in datapackage
    assert shown in {row["url"] for row in tsv(web / "logs/crawl.log.tsv")}
    assert shown in {row["via"] for row in tsv(web / "logs/skipped.tsv")}
    assert shown in {row["via"] for row in tsv(web / "logs/crawl.log.tsv")}
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        entities = [json.loads(line) for line in fh]
    assert any(e["url"] == shown and e["native_id"] == shown for e in entities)


def test_fr_crw_06_external_links(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    external_links: depth1\n    max_redirects: 0\n"
    result = run(project(tmp_path, f"{base_url}/crw/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    other = other_base(base_url)
    seen = all_urls(result.capture_dir)
    assert f"{other}/crw/elsewhere" in seen and f"{other}/crw/elsewhere.png" in seen
    assert f"{other}/crw/deeper" not in seen  # links of an external page are not followed
    pages = page_titles(result.capture_dir)
    assert pages[f"{other}/crw/elsewhere"]["external"] is True
    assert "external" not in pages[f"{base_url}/crw/"]


def test_fr_crw_07_type_filters_and_streams(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    skip_types: [video, .zip]\n    stream_limit: 1s\n"
    result = run(project(tmp_path, f"{base_url}/crw/media/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    seen = all_urls(result.capture_dir)
    assert f"{base_url}/crw/doc.pdf" in seen
    for name in ("movie.mp4", "clip", "files/archive.zip"):
        assert f"{base_url}/crw/{name}" not in seen, name
    skipped = {
        row["url"]: row["reason"] for row in tsv(result.capture_dir / "data/web/logs/skipped.tsv")
    }
    assert skipped[f"{base_url}/crw/movie.mp4"] == "skip_type:video"  # by extension
    assert skipped[f"{base_url}/crw/clip"] == "skip_type:video"  # by Content-Type
    assert skipped[f"{base_url}/crw/files/archive.zip"] == "skip_type:.zip"
    stream = warc_responses(result.capture_dir)[f"{base_url}/crw/stream"]
    assert stream.get_header("WARC-Truncated") == "time"


def test_fr_crw_07_accept_types(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    accept_types: [application/pdf]\n"
    result = run(project(tmp_path, f"{base_url}/crw/media/", options), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    seen = all_urls(result.capture_dir)
    assert f"{base_url}/crw/doc.pdf" in seen and f"{base_url}/crw/media/" in seen
    assert not [url for url in seen if url.endswith(("mp4", "clip", "stream", "zip"))]
    # a redirect has no type of its own: it is followed, its HTML target is saved
    assert f"{other_base(base_url)}/crw/far" in seen


def test_fr_crw_08_session_ids(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/crw/sess/", RULES), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    seen = all_urls(result.capture_dir)
    for path in ("a?x=1", "b", "c?sid=5", "d"):
        assert f"{base_url}/crw/sess/{path}" in seen, path
    assert not [url for url in seen if "ABC123" in url or "PHPSESSID" in url]
    # the server insists on its session id: the URL is taken as the server gives it
    assert seen[f"{base_url}/crw/sess/insist;jsessionid=XYZ"]["status"] == "200"


def test_fr_crw_09_deferred_retries(tmp_path: Path, base_url: str) -> None:
    network = FAST + "  timeouts:\n    read: 1s\n"
    result = run(project(tmp_path, f"{base_url}/crw/retry/", RULES, network=network), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    seen = all_urls(result.capture_dir)
    assert seen[f"{base_url}/crw/retry/flaky"]["status"] == "200"  # 503, then later 200
    assert seen[f"{base_url}/crw/retry/slow"]["status"] == "200"  # timeout, then later 200
    assert seen[f"{base_url}/crw/retry/always"]["status"] == "503"  # recorded after 2 retries
    log = tsv(result.capture_dir / "data/web/logs/crawl.log.tsv")
    assert len([row for row in log if row["url"].endswith("/crw/retry/always")]) == 1


def test_fr_net_09_response_timeout(tmp_path: Path, base_url: str) -> None:
    network = FAST + "  timeouts:\n    response: 1s\n"
    options = RULES + "    scope: page\n"
    result = run(project(tmp_path, f"{base_url}/crw/slowbody", options, network=network), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    record = warc_responses(result.capture_dir)[f"{base_url}/crw/slowbody"]
    assert record.get_header("WARC-Truncated") == "time"


def test_fr_net_10_headers(tmp_path: Path, base_url: str) -> None:
    network = FAST + "  headers:\n    Accept-Language: ru\n"
    options = RULES + "    scope: page\n"
    result = run(project(tmp_path, f"{base_url}/crw/lang", options, network=network), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    assert page_titles(result.capture_dir)[f"{base_url}/crw/lang"]["title"] == "lang ru"
    warc = next((result.capture_dir / "data/web/archive").glob("*.warc.gz"))
    assert b"maruvan-request-headers: Accept-Language: ru" in gzip.decompress(warc.read_bytes())

    # secrets in headers are refused: by the project check or by the network layer
    secret = FAST + "  headers:\n    Authorization: Bearer x\n"
    refused = run(project(tmp_path, f"{base_url}/crw/lang", options, network=secret), tmp_path)
    assert refused.exit_code == 5
    api_key = FAST + "  headers:\n    X-Api-Key: x\n"
    refused = run(project(tmp_path, f"{base_url}/crw/lang", options, network=api_key), tmp_path)
    assert refused.exit_code == 2 and refused.message and "credentials" in refused.message


def test_fr_net_11_cookie_jar(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/crw/cookie/set", RULES), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    title = page_titles(result.capture_dir)[f"{base_url}/crw/cookie/check"]["title"]
    assert title == "cookie lang=ru"
    assert not (result.capture_dir / ".tmp").exists()  # the jar stays out of the package


def test_fr_crw_11_seeds_file_and_ranges(tmp_path: Path, base_url: str) -> None:
    (tmp_path / "urls.txt").write_text(
        f"# list of pages\n{base_url}/crw/n/{{1..3}}\n\n{base_url}/crw/n/{{08..10}}  # padded\n",
        encoding="utf-8",
    )
    options = RULES + "    scope: page\n    seeds_file: urls.txt\n"
    result = run(project(tmp_path, f"{base_url}/crw/n/0", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    seen = all_urls(result.capture_dir)
    for n in ("0", "1", "2", "3", "08", "09", "10"):
        assert f"{base_url}/crw/n/{n}" in seen, n

    too_many = RULES + "    scope: page\n    seeds_file: urls.txt\n    max_pages: 5\n"
    assert run(project(tmp_path, f"{base_url}/crw/n/0", too_many), tmp_path).exit_code == 2
    escaping = RULES + "    scope: page\n    seeds_file: ../urls.txt\n"
    assert run(project(tmp_path, f"{base_url}/crw/n/0", escaping), tmp_path).exit_code == 2


def test_fr_crw_12_dry_run_rules(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    skip_types: [video]\n    exclude: ['/private/']\n"
    result = run(project(tmp_path, f"{base_url}/crw/", options), tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan
    rules = result.plan["rules"]
    assert rules["hosts"] == [base_url.split("://", 1)[1]]
    assert {item["id"]: item["patterns"] for item in rules["ignore_sets"]} == {
        "global": 190,
        "nosortedindex": 1,
    }
    assert rules["skip_types"] == ["video"] and rules["exclude"] == ["/private/"]
    assert rules["timeouts"] == {"connect": "10s", "read": "30s", "response": "30m"}
    assert rules["limits"]["max_pages"] == 10_000


def test_fr_job_08_dry_run_lists_size_limits(tmp_path: Path, base_url: str) -> None:
    """The plan names the limits that stop the crawl; a stopped crawl is not continued."""
    options = RULES + "    max_pages: 50\n    max_duration: 2h\n"
    result = run(project(tmp_path, f"{base_url}/crw/", options), tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan
    assert result.plan["limits"] == {
        "max_pages": 50,
        "max_bytes": 5_000_000_000,
        "max_duration": "2h",
        "max_file_bytes": 500_000_000,
    }


# --- S 0.2 items of the wpull and grab-site analysis ----------------------------------------


def test_fr_crw_13_duplicate_pages_stop_a_trap(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/crw/cal/", RULES), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    days = [url for url in all_urls(result.capture_dir) if "/crw/cal/" in url]
    # the first page has no day in its address; the second day repeats the first
    assert days == [f"{base_url}/crw/cal/{query}" for query in ("", "?d=1", "?d=2")]
    log = {row["url"]: row for row in tsv(result.capture_dir / "data/web/logs/crawl.log.tsv")}
    assert log[f"{base_url}/crw/cal/?d=2"]["note"] == f"dupe:{base_url}/crw/cal/?d=1"
    # the copy is saved: only its links are not followed
    assert f"{base_url}/crw/cal/?d=2" in page_titles(result.capture_dir)


def test_fr_crw_13_can_be_turned_off(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    dupe_detection: false\n    max_query_variants: 4\n"
    result = run(project(tmp_path, f"{base_url}/crw/cal/", options), tmp_path)
    assert result.exit_code == 0 and result.capture_dir
    days = [url for url in all_urls(result.capture_dir) if "/crw/cal/" in url]
    assert len(days) == 5  # the seed and 4 query variants


def test_fr_crw_14_links_from_javascript(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/crw/js/", RULES), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    seen = all_urls(result.capture_dir)
    for name in ("from-inline.png", "page.html", "app.js", "from-file.css"):
        assert f"{base_url}/crw/js/{name}" in seen, name
    assert f"{base_url}/crw/js/api/items" not in seen  # no extension: an API route
    assert not [url for url in seen if "example.invalid" in url or "${" in url]

    # in a storage of its own: a page that an earlier capture had is asked for without a link
    off = RULES + "    js_link_extraction: false\n"
    result = run(project(tmp_path, f"{base_url}/crw/js/", off), tmp_path / "off")
    assert result.capture_dir
    assert f"{base_url}/crw/js/page.html" not in all_urls(result.capture_dir)


def test_fr_crw_04_ignore_set_from_project_file(tmp_path: Path, base_url: str) -> None:
    (tmp_path / "mine.yaml").write_text(
        "id: mine\ndescription: test\npatterns:\n  - '/crw/sess/c'\n", encoding="utf-8"
    )
    options = RULES + "    ignore_sets: [global, mine.yaml]\n"
    result = run(project(tmp_path, f"{base_url}/crw/sess/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert f"{base_url}/crw/sess/c?sid=5" not in all_urls(result.capture_dir)
    assert "ignore:mine" in skipped_reasons(result.capture_dir)

    missing = RULES + "    ignore_sets: [global, nothere.yaml]\n"
    assert run(project(tmp_path, f"{base_url}/crw/sess/", missing), tmp_path).exit_code == 2


def test_fr_net_12_host_overrides(tmp_path: Path, base_url: str) -> None:
    port = base_url.rsplit(":", 1)[1]
    network = FAST + "  host_overrides:\n    archived.test: 127.0.0.1\n"
    options = RULES + "    scope: page\n"
    url = f"http://archived.test:{port}/crw/n/1"
    result = run(project(tmp_path, url, options, network=network), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    record = warc_responses(result.capture_dir)[url]  # the WARC keeps the host name
    assert record.get_header("WARC-IP-Address") == "127.0.0.1"
    warc = next((result.capture_dir / "data/web/archive").glob("*.warc.gz"))
    assert b"maruvan-host-overrides: archived.test=127.0.0.1" in gzip.decompress(warc.read_bytes())
    manifest = json.loads((result.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["environment"]["host_overrides"] == {"archived.test": "127.0.0.1"}

    bad = FAST + "  host_overrides:\n    archived.test: not-an-ip\n"
    assert run(project(tmp_path, url, options, network=bad), tmp_path).exit_code == 2
    proxied = bad.replace("not-an-ip", "127.0.0.1") + "  proxy: http://127.0.0.1:9\n"
    assert run(project(tmp_path, url, options, network=proxied), tmp_path).exit_code == 2


def test_fr_crw_15_crawl_hooks(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from maruvan_core.plugin_api import CrawlHook, HookResponse

    seen_responses: list[str] = []

    class Narrow(CrawlHook):
        def accept_url(self, url: str, kind: str, via: str | None) -> bool:
            return "/crw/sess/b" not in url

        def check_response(self, response: HookResponse) -> str | None:
            return "nope" if "/crw/sess/c" in response.url else None

        def extra_urls(self, response: HookResponse) -> list[tuple[str, str]]:
            if response.url.endswith("/crw/sess/"):
                assert response.body and b"jsessionid" in response.body
                return [(f"{base_url}/crw/n/7", "page"), ("http://example.invalid/", "page")]
            return []

        def on_response(self, response: HookResponse) -> None:
            seen_responses.append(response.url)

        def wait_time(self, url: str) -> float:
            return 0.01

    class Broken(CrawlHook):
        def on_response(self, response: HookResponse) -> None:
            raise RuntimeError("hook bug")

    import maruvan_strategies.web_site_http as crawler

    monkeypatch.setattr(
        crawler, "discover_crawl_hooks", lambda: {"narrow": Narrow, "broken": Broken}
    )
    options = RULES + "    hooks: [narrow, broken]\n"
    result = run(project(tmp_path, f"{base_url}/crw/sess/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    seen = all_urls(result.capture_dir)
    assert f"{base_url}/crw/n/7" in seen  # suggested by the hook, inside the scope
    assert not [url for url in seen if "example.invalid" in url]  # outside: refused
    assert f"{base_url}/crw/sess/b" not in seen and f"{base_url}/crw/sess/c?sid=5" not in seen
    reasons = skipped_reasons(result.capture_dir)
    assert {"hook:narrow", "hook:narrow:nope"} <= reasons
    assert f"{base_url}/crw/sess/" in seen_responses

    unknown = RULES + "    hooks: [absent]\n"
    assert run(project(tmp_path, f"{base_url}/crw/sess/", unknown), tmp_path).exit_code == 2


# --- C items of the wpull and grab-site analysis -------------------------------------------


def test_warcinfo_fields_and_iipc_names(tmp_path: Path, base_url: str) -> None:
    path = project(tmp_path, f"{base_url}/crw/n/1", RULES + "    scope: page\n")
    path.write_text(
        path.read_text(encoding="utf-8") + 'operator: "Test archive"\n', encoding="utf-8"
    )
    result = run(path, tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    [warc] = (result.capture_dir / "data/web/archive").glob("*.warc.gz")
    # IIPC: prefix-timestamp-serial-<capture id instead of the host name> (FR-STO-04)
    assert re.fullmatch(r"maruvan-\d{14}-00000-cap_[0-9a-z]{26}\.warc\.gz", warc.name)
    with warc.open("rb") as fh:
        info = next(iter(ArchiveIterator(fh))).content_stream().read().decode()
    for field in ("operator: Test archive", "robots: pages", "http-header-user-agent: Maruvan/"):
        assert field in info, field
    assert socket.gethostname() not in info


def test_fr_sto_13_segment_closed_event(tmp_path: Path, base_url: str) -> None:
    events: list[dict[str, Any]] = []
    path = project(tmp_path, f"{base_url}/crw/n/1", RULES + "    scope: page\n")
    result = run(path, tmp_path, events=Emitter(events.append))
    assert result.exit_code == 0 and result.capture_dir
    [segment] = [e["data"]["warc_segment"] for e in events if "warc_segment" in e.get("data", {})]
    final = result.capture_dir / segment["path"]
    assert segment["path"].startswith("data/web/archive/") and final.exists()
    assert segment["sha256"] == sha256_file(final) and segment["bytes"] == final.stat().st_size


def test_fr_net_13_bind_address_and_family(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    scope: page\n"
    url = f"{base_url}/crw/n/1"
    for network in (
        FAST + "  bind_address: 127.0.0.1\n",
        FAST + "  ip_family: ipv4\n",
    ):
        result = run(project(tmp_path, url, options, network=network), tmp_path)
        assert result.exit_code == 0, result.message
    mismatch = FAST + "  bind_address: 127.0.0.1\n  ip_family: ipv6\n"
    assert run(project(tmp_path, url, options, network=mismatch), tmp_path).exit_code == 2
    not_ip = FAST + "  bind_address: eth0\n"
    assert run(project(tmp_path, url, options, network=not_ip), tmp_path).exit_code == 2


def test_fr_net_14_jitter(monkeypatch: pytest.MonkeyPatch) -> None:
    import maruvan_strategies.web_site_http as crawler

    monkeypatch.setattr(crawler.random, "uniform", lambda low, high: high)
    pacer = HostPacer(clock=lambda: 100.0)
    limiter = crawler.HostLimiter(10.0, 1, jitter=0.5, pacer=pacer)
    asyncio.run(limiter.wait_turn("a.org"))
    # the next turn of the host comes 0.1 s plus half of it later
    assert pacer.reserve("a.org", 0.001) == pytest.approx(0.15)


def test_fr_crw_16_escaped_fragment(tmp_path: Path, base_url: str) -> None:
    options = RULES + "    escaped_fragment: true\n"
    result = run(project(tmp_path, f"{base_url}/crw/ajax/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    titles = {page.get("title") for page in page_titles(result.capture_dir).values()}
    assert {"Ajax app", "Snapshot /news/1", "Snapshot home"} <= titles
    off = run(project(tmp_path, f"{base_url}/crw/ajax/", RULES), tmp_path)
    assert off.capture_dir
    assert not [url for url in all_urls(off.capture_dir) if "_escaped_fragment_" in url]


def test_fr_crw_17_pause_on_low_memory(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import maruvan_strategies.web_site_http as crawler

    readings = iter([50_000_000, 50_000_000])
    monkeypatch.setattr(crawler, "available_memory", lambda: next(readings, 10_000_000_000))
    monkeypatch.setattr(crawler, "MEMORY_PAUSE", 0.01)
    monkeypatch.setattr(crawler, "MEMORY_CHECK_EVERY", 0.0)
    events: list[dict[str, Any]] = []
    path = project(tmp_path, f"{base_url}/crw/n/1", RULES + "    scope: page\n")
    result = run(path, tmp_path, events=Emitter(events.append))
    assert result.exit_code == 0 and result.capture_dir
    waits = [e for e in events if e["event"] == "wait" and "min_free_memory" in e["message"]]
    assert len(waits) == 2
    assert f"{base_url}/crw/n/1" in all_urls(result.capture_dir)


def test_fr_crw_17_available_memory() -> None:
    from maruvan_core.system import available_memory

    free = available_memory()
    assert free is None or free > 0


@pytest.fixture(scope="module")
def untrusted_https() -> Iterator[str]:
    """An HTTPS site whose certificate comes from a CA the client does not trust."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    trustme.CA().issue_cert("127.0.0.1").configure_cert(context)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    httpd.handle_error = lambda request, address: None  # type: ignore[method-assign]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"https://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("site", ["untrusted_https", "closed_port"])
def test_fr_crw_09_unreachable_site_is_unavailable(
    tmp_path: Path, request: pytest.FixtureRequest, site: str
) -> None:
    """A crawl that reaches no page of the site is not a complete capture (exit code 8)."""
    base = request.getfixturevalue(site) if site != "closed_port" else "http://127.0.0.1:9"
    events: list[dict[str, Any]] = []
    result = run(project(tmp_path, f"{base}/site/"), tmp_path, events=Emitter(events.append))
    assert result.exit_code == ExitCode.UNAVAILABLE, result.message
    assert result.message and "nothing was saved" in result.message
    assert ("network.ca_bundle" in result.message) == (site == "untrusted_https")
    assert result.capture_dir is None and result.manifest is None
    storage = tmp_path / "storage"
    assert not list(storage.rglob("maruvan.json"))
    assert not list(storage.rglob("*.partial"))  # nothing is left to resume
    finished = [e for e in events if e["event"] == "finished"]
    assert [(e["exit_code"], e["state"]) for e in finished] == [(8, "failed")]


GONE = (
    "    scope: prefix\n    use_sitemaps: false\n    max_retries: 1\n    concurrency: 1\n"
    "    max_host_outage: {outage}\n"
)


def partials(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "storage").rglob("*.partial"))


def test_fr_crw_09_site_that_stops_responding_keeps_its_queue(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A site that answered, then went silent, is waited for; the queue is kept (FR-JOB-07)."""
    import maruvan_strategies.web_site_http as crawler

    monkeypatch.setattr(crawler, "HOST_PAUSE_FIRST", 0.05)
    path = project(tmp_path, f"{base_url}/crw/gone/", GONE.format(outage="1s"))
    events: list[dict[str, Any]] = []
    result = run(path, tmp_path, events=Emitter(events.append))
    assert result.exit_code == ExitCode.ERROR, result.message
    assert result.message and "stopped answering" in result.message
    assert "5 URLs are left" in result.message and "run the same command later" in result.message
    netloc = base_url.split("://", 1)[1]
    waits = [e for e in events if e["event"] == "wait" and netloc in e["message"]]
    assert len(waits) >= 2  # growing pauses before the host is given up
    assert waits[1]["seconds"] > waits[0]["seconds"]
    assert result.capture_dir is None and len(partials(tmp_path)) == 1

    # the site is still silent: a run that saves nothing new finishes the capture
    events.clear()
    result = run(path, tmp_path, events=Emitter(events.append))
    assert result.exit_code == ExitCode.PARTIAL, result.message
    assert result.message and "stopped responding" in result.message
    assert any("resuming crawl" in str(e.get("message")) for e in events)
    capture = result.capture_dir
    assert capture is not None and not partials(tmp_path)
    bagit.Bag(str(capture)).validate()
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert manifest["status"] == "partial"
    coverage = manifest["coverage"]
    assert coverage["complete"] is False
    assert coverage["unreachable_hosts"] == [netloc]
    assert "stopped_by" not in coverage  # no limit was reached
    assert manifest["stats"]["pages"] == 1
    skipped = {item["reason"]: item["count"] for item in coverage["skipped"]}
    assert manifest["stats"]["errors"] + skipped["host_unreachable"] == 5
    assert "Maruvan-Status: partial" in (capture / "bag-info.txt").read_text(encoding="utf-8")


def test_fr_job_07_crawl_continues_when_the_site_is_back(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same command continues a crawl whose site went away, in the same capture."""
    path = project(tmp_path, f"{base_url}/crw/gone/", GONE.format(outage="0s"))
    result = run(path, tmp_path)
    assert result.exit_code == ExitCode.ERROR, result.message
    assert len(partials(tmp_path)) == 1

    monkeypatch.setattr(Handler, "gone", False)
    result = run(path, tmp_path)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture is not None and not partials(tmp_path)
    assert len(list(capture.parent.iterdir())) == 1  # one capture, not a new crawl
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    assert manifest["stats"]["pages"] == 6 and manifest["stats"]["errors"] == 0
    saved = all_urls(capture)
    assert all(f"{base_url}/crw/gone/{i}" in saved for i in range(1, 6))


def test_fr_crw_09_short_outage_loses_no_url(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """URLs wait while their host is down, without losing attempts (FR-CRW-09)."""
    import maruvan_strategies.web_site_http as crawler

    monkeypatch.setattr(crawler, "HOST_PAUSE_FIRST", 0.05)
    monkeypatch.setattr(Handler, "stalls", 3)
    events: list[dict[str, Any]] = []
    path = project(tmp_path, f"{base_url}/crw/stall/", GONE.format(outage="1m"))
    result = run(path, tmp_path, events=Emitter(events.append))
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    manifest = json.loads((result.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    # three failures in a row, one URL twice: with max_retries 1 it would have been lost
    assert manifest["stats"]["pages"] == 6 and manifest["stats"]["errors"] == 0
    assert [e for e in events if e["event"] == "wait" and "does not answer" in e["message"]]
    assert any("answers again" in str(e.get("message")) for e in events)


def test_fr_crw_09_files_that_break_off_do_not_stop_the_crawl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some networks cut the large files of a site whose pages come whole: the site is there."""
    site = AppSite()
    files = [f"/big{n}.js" for n in range(4)]
    site.put("/", "".join(f"<script src={name}></script>" for name in files) + "<a href=/next>n")
    site.put("/next", "<title>Next</title>")
    for name in files:
        site.put(name, "/" * 40_000, "text/javascript")
    site.breaks = dict.fromkeys(files, 99)
    events: list[dict[str, Any]] = []
    options = "    use_sitemaps: false\n    max_retries: 1\n    concurrency: 1\n"
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", options)
        result = run(path, tmp_path, events=Emitter(events.append))
    assert result.exit_code == 0, result.message
    assert result.manifest is not None
    assert result.manifest["stats"]["pages"] == 2 and result.manifest["stats"]["errors"] == 4
    assert not [e for e in events if e["event"] == "wait" and "does not answer" in e["message"]]


# --- FR-CRW-18, FR-CRW-19: queue order and the goal of a capture ---------------------------

GOAL_RULES = RULES + "    concurrency: 1\n"
GOAL_REQUISITES = (
    "style.css",
    "app.js",
    "loader",
    "font",
    "photo.jpg",
    "img?id=1",
    "favicon.ico",
    "a.png",
    "frame.png",
    "clip.mp4",
)


def goal_log(capture: Path, base_url: str, name: str = "crawl.log.tsv") -> list[str]:
    """URLs of the goal site in a log, in its order, without the common prefix."""
    prefix = f"{base_url}/crw/goal/"
    rows = tsv(capture / "data/web/logs" / name)
    return [row["url"].removeprefix(prefix) for row in rows if row["url"].startswith(prefix)]


def goal_skipped(capture: Path, base_url: str) -> dict[str, str]:
    prefix = f"{base_url}/crw/goal/"
    rows = tsv(capture / "data/web/logs/skipped.tsv")
    return {r["url"].removeprefix(prefix): r["reason"] for r in rows if r["url"].startswith(prefix)}


def test_fr_crw_18_replay_order_is_the_default(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/crw/goal/", GOAL_RULES), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    order = goal_log(result.capture_dir, base_url)
    # requisites of a page come before the next pages: each saved page replays
    assert order[0] == ""
    assert max(order.index(n) for n in ("style.css", "img?id=1", "frame")) < order.index("a")
    manifest = json.loads((result.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    assert "goal" not in manifest["coverage"]


def test_fr_crw_18_content_first(tmp_path: Path, base_url: str) -> None:
    options = GOAL_RULES + "    goal: content\n"
    result = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    # pages, the frame, documents, images, video, then styles (with their image), fonts, scripts
    assert goal_log(result.capture_dir, base_url) == [
        "",
        "a",
        "b",
        "c",
        "frame",
        "report.pdf",
        "data.csv",
        "files/scan.pdf",
        "favicon.ico",
        "photo.jpg",
        "img?id=1",
        "a.png",
        "frame.png",
        "clip.mp4",
        "style.css",
        "bg.png",
        "font",
        "app.js",
        "loader",
    ]
    manifest = json.loads((result.capture_dir / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["coverage"]["goal"] == "content"
    assert manifest["coverage"]["priority"][:3] == ["page", "frame", "document"]


def test_fr_crw_18_own_priority(tmp_path: Path, base_url: str) -> None:
    options = GOAL_RULES + "    priority: [document, page]\n"
    result = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    order = goal_log(result.capture_dir, base_url)
    assert order[:7] == ["", "report.pdf", "data.csv", "files/scan.pdf", "a", "b", "c"]
    assert set(order[7:]) >= {"frame", "style.css", "img?id=1", "clip.mp4"}  # unlisted: last


def test_fr_crw_19_goal_text(tmp_path: Path, base_url: str) -> None:
    unasked = ("/crw/goal/img", "/crw/goal/loader", "/crw/goal/font", "/crw/goal/photo.jpg")
    before = [Handler.hits[path] for path in unasked]
    options = GOAL_RULES + "    goal: text\n"
    result = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path)
    assert result.exit_code == 0, result.message
    capture = result.capture_dir
    assert capture
    # pages, the frame and documents; a PDF sent as application/octet-stream is kept
    assert goal_log(capture, base_url) == [
        "",
        "a",
        "b",
        "c",
        "frame",
        "report.pdf",
        "data.csv",
        "files/scan.pdf",
    ]
    skipped = goal_skipped(capture, base_url)
    for name in GOAL_REQUISITES:
        assert skipped[name] == "accept_types", name
    # requisites are judged by their extension or tag: they are never requested
    assert [Handler.hits[path] for path in unasked] == before
    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    assert manifest["coverage"]["goal"] == "text"
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    assert all_urls(capture)[f"{base_url}/crw/goal/frame"]["mime"] == "text/html"


def test_fr_crw_19_goal_pages(tmp_path: Path, base_url: str) -> None:
    options = GOAL_RULES + "    goal: pages\n"
    result = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir
    assert goal_log(result.capture_dir, base_url) == ["", "a", "b", "c", "frame"]
    skipped = goal_skipped(result.capture_dir, base_url)
    for name in ("report.pdf", "data.csv", "files/scan.pdf", *GOAL_REQUISITES):
        assert skipped[name] == "accept_types", name


def test_fr_crw_12_dry_run_shows_goal_and_priority(tmp_path: Path, base_url: str) -> None:
    default = run(project(tmp_path, f"{base_url}/crw/goal/", RULES), tmp_path, dry_run=True)
    assert default.exit_code == 0 and default.plan
    rules = default.plan["rules"]
    assert (rules["goal"], rules["priority"], rules["accept_types"]) == ("replay", "replay", [])

    options = RULES + "    goal: text\n"
    text = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path, dry_run=True)
    assert text.exit_code == 0 and text.plan
    rules = text.plan["rules"]
    assert rules["goal"] == "text" and rules["accept_types"] == ["document"]
    assert rules["priority"][:4] == ["page", "frame", "document", "archive"]

    options = RULES + "    goal: text\n    priority: [document, page]\n"
    own = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path, dry_run=True)
    assert own.exit_code == 0 and own.plan
    assert own.plan["rules"]["priority"] == ["document", "page"]

    options = RULES + "    priority: [page, pictures]\n"
    bad = run(project(tmp_path, f"{base_url}/crw/goal/", options), tmp_path, dry_run=True)
    assert bad.exit_code == ExitCode.INVALID
    problem = next(p for p in bad.problems if p.path == "strategy.options.priority")
    assert "pictures" in problem.message
