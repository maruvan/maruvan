"""Strategy web.page.browser: recording in a real browser (catalog 1.2, AC-05).

The tests need Playwright and a browser (Chrome, Edge or Chromium for Playwright);
without them they are skipped.
"""

from __future__ import annotations

import gzip
import io
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import bagit
import pytest
from jsonschema import Draft202012Validator
from warcio.archiveiterator import ArchiveIterator

import maruvan_schemas
from app_site import AppSite
from bandwidth_fixture import Counted
from browser_fixture import browser_available
from http_server import serve
from maruvan_core.exitcodes import ExitCode
from maruvan_core.normalize import normalize_capture
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.registry import discover_normalizers
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.screenshots import compare_screenshots
from maruvan_core.viewer import page_thumbnails
from maruvan_core.wacz import search_pages
from maruvan_strategies import browser as browsers
from maruvan_strategies.web_page_browser import PAGES, WebPageBrowser, WebPageBrowserOptions
from maruvan_strategies.web_site_http import WebSiteHttp
from pages_fixture import Website

pytest.importorskip("playwright")

FAST = "network:\n  per_host_rps: 1000\n"


pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def project(tmp_path: Path, url: str, options: str = "", network: str = FAST) -> Path:
    path = tmp_path / "page.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: test-page\ntitle: Test page\n'
        f"description: Browser test.\ntarget:\n  url: {url}\n{network}"
        "strategy:\n  id: web.page.browser\n" + (f"  options:\n{options}" if options else ""),
        encoding="utf-8",
    )
    return path


def run(path: Path, tmp_path: Path, **kwargs: Any) -> RunResult:
    return run_project(
        RunRequest(path=path, storage_root=tmp_path / "storage", http_backoff=0, **kwargs)
    )


def records(capture: Path) -> list[dict[str, Any]]:
    found = []
    for warc in sorted((capture / "data/web/archive").glob("*.warc.gz")):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                headers = record.http_headers
                found.append(
                    {
                        "type": record.rec_type,
                        "uri": record.rec_headers.get_header("WARC-Target-URI"),
                        "content_type": record.rec_headers.get_header("Content-Type"),
                        "status": headers.get_statuscode() if headers else None,
                        "headers": dict(headers.headers) if headers else {},
                        "protocol": headers.protocol if headers else None,
                        "body": record.content_stream().read(),
                    }
                )
    return found


def cdxj(capture: Path) -> list[tuple[str, str, dict[str, Any]]]:
    lines = (capture / "data/web/indexes/index.cdxj").read_text(encoding="utf-8").splitlines()
    return [(k, ts, json.loads(data)) for k, ts, data in (line.split(" ", 2) for line in lines)]


def entities(capture: Path) -> list[dict[str, Any]]:
    with gzip.open(capture / "data/normalized/entities.jsonl.gz", "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


@pytest.fixture(scope="module")
def js_capture(tmp_path_factory: pytest.TempPathFactory, base_url: str) -> RunResult:
    """One full capture of the JavaScript page, shared by the tests below."""
    tmp_path = tmp_path_factory.mktemp("js")
    options = (
        f"    urls: [{base_url}/js/plain]\n"
        "    pdf: true\n"
        "    dom_snapshot: true\n"
        "    scroll_timeout: 30\n"
        '    expand_selectors: ["button.more"]\n'
    )
    result = run(project(tmp_path, f"{base_url}/js/redirect", options), tmp_path)
    assert result.exit_code == 0, result.message
    return result


def test_ac_05_content_from_javascript_and_lazy_loading(js_capture: RunResult) -> None:
    capture = js_capture.capture_dir
    assert capture is not None
    bagit.Bag(str(capture)).validate()
    paths = {data["url"].split("/js/", 1)[-1] for _, _, data in cdxj(capture)}
    # requests made by scripts, by scrolling and by the "show more" click are all saved
    for path in (
        "",
        "redirect",
        "style.css",
        "api/items",
        "api/search",
        "api/extra",
        "lazy.png",
        "api/more?page=1",
        "api/more?page=2",
        "api/more?page=3",
        "clip.mp4",
        "plain",
    ):
        assert path in paths, path

    page = next(e for e in entities(capture) if e["url"].endswith("/js/"))
    for text in (
        "Статический текст",
        "Пункт 3",
        "Найдено: архив",
        "Скрытый текст",
        "Дополнительно",
        "Порция 3",
    ):
        assert text in page["text"], text
    assert page["title"] == "JS page" and page["lang"] == "ru"
    assert page["extra"]["requested_url"].endswith("/js/redirect")
    validator = Draft202012Validator(maruvan_schemas.load("entity"))
    for entity in entities(capture):
        validator.validate(entity)


def test_screenshot_thumbnail_pdf_and_dom(js_capture: RunResult) -> None:
    capture = js_capture.capture_dir
    assert capture is not None
    data = capture / "data"
    png = (data / "screenshots/1.png").read_bytes()
    assert png.startswith(b"\x89PNG")
    # full page: taller than the 768 px viewport (the page has a 3000 px spacer and a feed)
    height = int.from_bytes(png[20:24], "big")
    assert height > 3000
    assert (data / "screenshots/1.thumb.webp").read_bytes()[8:12] == b"WEBP"
    # the list of pages finds the thumbnail by the address of the page (FR-VIEW-12)
    listed = {page["url"] for page in search_pages(data / "web")["pages"]}
    thumbnails = page_thumbnails(capture)
    assert thumbnails and set(thumbnails) <= listed
    assert (data / "files/1.pdf").read_bytes().startswith(b"%PDF")
    dom = (data / "files/1.html").read_text(encoding="utf-8")
    assert "Пункт 2" in dom and "<script" not in dom and "<base " in dom
    assert (data / "screenshots/2.png").exists()

    manifest = json.loads((capture / "maruvan.json").read_text(encoding="utf-8"))
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)
    roles = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert roles["data/screenshots/1.png"] == "screenshot"
    assert roles["data/files/1.pdf"] == "pdf"
    assert roles["data/files/1.html"] == "view"
    names = {s["name"] for s in manifest["software"]}
    assert "playwright" in names and names & {"chrome", "msedge", "chromium"}
    assert "Maruvan/" in manifest["environment"]["user_agent"]
    assert manifest["environment"]["browser"]
    assert manifest["stats"]["pages"] == 2 and manifest["stats"]["entities"] == {"page": 2}
    assert manifest["coverage"]["complete"] is True


def test_fr_diff_05_two_captures_of_a_page(tmp_path: Path) -> None:
    """The picture of a page that did not change is the same file, and a page that the site leads
    to another address in every capture is still one page."""
    site = AppSite()
    site.put("/same", "<title>About</title><h1>About</h1>")
    captures = []
    with site.serve() as origin:
        path = project(tmp_path, f"{origin}/", f"    urls: [{origin}/same, {origin}/news]\n")
        for hours, month in (("9 to 18", "/2026/05"), ("10 to 19", "/2026/06")):
            site.put("/", f"<title>Visit</title><h1>Open from {hours}</h1>")
            site.put(month, f"<title>News</title><h1>News of {month}</h1>")
            site.move("/news", month)
            result = run(path, tmp_path)
            assert result.exit_code == 0 and result.capture_dir is not None, result.message
            captures.append(result.capture_dir)
    found = {one["url"].removeprefix(origin): one for one in compare_screenshots(*captures)}
    assert {url: one["same"] for url, one in found.items()} == {
        "/": False,
        "/same": True,
        "/news": False,
    }
    for one in found.values():
        for side, capture in (("before", captures[0]), ("after", captures[1])):
            assert Path(one[side]["path"]).parent == capture / "data/screenshots"
            assert (one[side]["width"], one[side]["whole"]) == (1366, True)


def test_warc_records_as_the_page_received_them(js_capture: RunResult) -> None:
    capture = js_capture.capture_dir
    assert capture is not None
    found = records(capture)

    def record(suffix: str, kind: str = "response") -> dict[str, Any]:
        return next(r for r in found if r["type"] == kind and r["uri"].endswith(suffix))

    assert record("/js/redirect")["status"] == "302"
    # the browser hands bodies back decoded: the stored headers describe the stored payload
    css = record("/style.css")
    assert css["body"].startswith(b"body{")
    assert "Content-Encoding" not in css["headers"]
    assert css["headers"]["Content-Length"] == str(len(css["body"]))
    # a POST keeps its body in the request record
    search = record("/api/search", "request")
    assert search["protocol"] == "POST" and json.loads(search["body"]) == {"q": "архив"}
    # screenshot and DOM snapshot as resource records (catalog 1.2, step 6)
    screenshot = next(r for r in found if r["uri"] and r["uri"].startswith("urn:maruvan:screen"))
    assert screenshot["type"] == "resource" and screenshot["content_type"] == "image/png"
    assert screenshot["uri"].endswith("/js/") and screenshot["body"].startswith(b"\x89PNG")
    dom = next(r for r in found if r["uri"] and r["uri"].startswith("urn:maruvan:dom:"))
    assert dom["body"].startswith(b"<!DOCTYPE html>")
    # robots.txt is saved (ADR-0006, point 6); the recording is described in warcinfo
    assert record("/robots.txt")["status"] == "200"
    info = next(r for r in found if r["type"] == "warcinfo")["body"].decode()
    assert "maruvan-browser: " in info and "Content-Encoding is removed" in info
    assert "maruvan-robots-policy: pages" in info


def test_index_matches_cdxj_indexer(js_capture: RunResult) -> None:
    """Keys of the index, POST included, are what replay tools compute (cdxj-indexer)."""
    cdxj_indexer = pytest.importorskip("cdxj_indexer.main")
    capture = js_capture.capture_dir
    assert capture is not None
    out = io.StringIO()
    warcs = sorted(str(p) for p in (capture / "data/web/archive").glob("*.warc.gz"))
    cdxj_indexer.write_cdx_index(out, warcs, {"post_append": True})

    def slashless(key: str) -> str:
        # the SURT of pywb drops a trailing slash of the path; ReplayWeb.page and
        # web.site.http keep it, so does this strategy
        return re.sub(r"/(?=\?|$)", "", key)

    theirs = {}
    for line in out.getvalue().splitlines():
        key, ts, data = line.split(" ", 2)
        fields = json.loads(data)
        theirs[(slashless(key), ts, fields["offset"])] = fields
    ours = {(slashless(key), ts, data["offset"]): data for key, ts, data in cdxj(capture)}
    assert set(ours) == set(theirs)
    key, post = next((k, data) for k, data in ours.items() if data.get("method") == "POST")
    assert post["requestBody"] == theirs[key]["requestBody"] == urlencode({"q": "архив"})


def test_pages_and_logs_in_wacz(js_capture: RunResult) -> None:
    capture = js_capture.capture_dir
    assert capture is not None
    web = capture / "data/web"
    pages = [json.loads(line) for line in (web / "pages/pages.jsonl").read_text().splitlines()]
    assert pages[0]["format"] == "json-pages-1.0"
    assert [p["title"] for p in pages[1:]] == ["JS page", "Plain"]
    assert pages[1]["url"].endswith("/js/")  # the final URL after the redirect
    package = json.loads((web / "datapackage.json").read_text(encoding="utf-8"))
    assert package["mainPageUrl"].endswith("/js/")
    log = (web / "logs/crawl.log.tsv").read_text(encoding="utf-8").splitlines()
    assert log[0].startswith("time\tstatus")
    assert any("\tpage\t" in line and line.split("\t")[5].endswith("/js/") for line in log)


def test_fr_ent_07_the_text_of_the_screen_is_in_the_raw_layer(js_capture: RunResult) -> None:
    capture = js_capture.capture_dir
    assert capture is not None and js_capture.manifest is not None
    lines = (capture / "data" / PAGES).read_text(encoding="utf-8").splitlines()
    first, second = (json.loads(line) for line in lines)
    page = entities(capture)[0]
    assert first["url"].endswith("/js/redirect") and first["final_url"] == page["url"]
    assert first["text"].strip() == page["text"]
    assert (first["title"], first["status"], first["error"]) == ("JS page", 200, None)
    assert first["files"]["dom"] == page["extra"]["dom_snapshot"]
    assert f"offset:{first['record']['offset']}" == page["raw_ref"]["locator"]
    assert second["n"] == 2 and second["title"] == "Plain"
    schemas = {a["path"]: a.get("schema") for a in js_capture.manifest["artifacts"]}
    assert schemas[f"data/{PAGES}"] == "urn:maruvan:format:browser-pages:1.0"


def test_fr_ent_07_two_addresses_of_one_page(tmp_path: Path, base_url: str) -> None:
    options = f"    urls: [{base_url}/js/]\n    autoscroll: false\n    screenshot: false\n"
    result = run(project(tmp_path, f"{base_url}/js/redirect", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    first, second = entities(result.capture_dir)
    assert first["native_id"] == second["native_id"] and first["id"] != second["id"]
    assert "requested_url" in first["extra"] and "requested_url" not in second["extra"]
    check = normalize_capture(result.capture_dir, discover_normalizers())
    assert (check.status, check.entities) == ("same", 2)


def test_dry_run_reports_browser_and_pages(tmp_path: Path, base_url: str) -> None:
    path = project(tmp_path, f"{base_url}/js/", f"    urls: [{base_url}/js/plain]\n")
    result = run(path, tmp_path, dry_run=True)
    assert result.exit_code == 0 and result.plan is not None
    assert result.plan["pages"] == [f"{base_url}/js/", f"{base_url}/js/plain"]
    assert result.plan["browser"] and result.plan["estimate"]["pages"] == 2
    assert not (tmp_path / "storage").exists()


def test_robots_disallowed_page_needs_consent(tmp_path: Path, base_url: str) -> None:
    result = run(project(tmp_path, f"{base_url}/site/private/secret"), tmp_path)
    assert result.exit_code == ExitCode.USAGE
    assert "save_disallowed_seeds" in (result.message or "")


def test_fr_net_06_wildcards_of_robots_txt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = Website(tmp_path)
    site.strategy, site.options = "web.page.browser", {"autoscroll": False, "screenshot": False}
    with site.serve(monkeypatch):
        site.put("/a/tree/main", "/a/b", "/parts/a.css")
        site.within["/a/b"] = '<link rel="stylesheet" href="/parts/a.css">'
        site.robots = "User-agent: *\nDisallow: /*/tree/\nDisallow: /*.css$\n"
        site.url = f"{site.origin}/a/tree/main"
        result = site.run()
        assert result.exit_code == ExitCode.USAGE and "robots.txt disallows" in str(result.message)
        assert site.asked == []
        # the parts of a page follow the rules only with the policy ``all``
        site.url = f"{site.origin}/a/b"
        for policy in ("pages", "all"):
            site.asked.clear()
            site.network = f"  per_host_rps: 1000\n  robots_policy: {policy}\n"
            result = site.run()
            assert result.exit_code == 0, result.message
            assert ("/parts/a.css" in site.asked) is (policy == "pages")


def test_bot_check_is_not_bypassed(tmp_path: Path, base_url: str) -> None:
    options = "    screenshot: false\n    autoscroll: false\n"
    result = run(project(tmp_path, f"{base_url}/js/busy", options), tmp_path)
    assert result.exit_code == ExitCode.BLOCKED


def test_failed_page_makes_the_capture_partial(tmp_path: Path, base_url: str) -> None:
    options = "    urls: [http://127.0.0.1:9/nothing]\n    autoscroll: false\n"
    result = run(project(tmp_path, f"{base_url}/js/plain", options), tmp_path)
    assert result.exit_code == ExitCode.PARTIAL
    assert result.manifest is not None
    pages = result.manifest["coverage"]["pages"]
    assert pages[0]["status"] == 200 and "error" in pages[1]
    assert result.capture_dir is not None
    rows = (result.capture_dir / "data" / PAGES).read_text(encoding="utf-8").splitlines()
    assert [json.loads(row)["record"] is None for row in rows] == [False, True]


def test_a_file_that_the_network_cut_is_not_saved_as_whole(tmp_path: Path) -> None:
    site = AppSite()
    whole = "/" * 40_000
    names = ["/once.js", "/never.js", "/stuck.js"]
    site.put(
        "/", "<title>Files</title>" + "".join(f"<script async src={n}></script>" for n in names)
    )
    for name in names:
        site.put(name, whole, "text/javascript")
    site.breaks = {"/once.js": 1, "/never.js": 99}
    site.hangs = {"/stuck.js"}
    network = FAST + "  timeouts: {read: 1s}\n"
    with site.serve() as origin:
        options = "    wait_timeout: 1\n    autoscroll: false\n"
        result = run(project(tmp_path, f"{origin}/", options, network), tmp_path)
    assert result.exit_code == 0 and result.capture_dir is not None, result.message
    saved = {r["uri"]: r["body"] for r in records(result.capture_dir) if r["type"] == "response"}
    assert saved[f"{origin}/once.js"] == whole.encode()
    assert not {f"{origin}/never.js", f"{origin}/stuck.js"} & saved.keys()
    assert result.manifest is not None and result.manifest["stats"]["errors"] == 2
    # what came at the second try is not named as lost
    assert {"reason": "failed", "count": 2} in result.manifest["coverage"]["skipped"]


def test_fr_net_07_the_browser_keeps_the_limit(
    tmp_path: Path, refused_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It goes through the gate, and the capture is as it was without one."""
    counted = Counted(monkeypatch, tmp_path)
    monkeypatch.setattr(browsers, "system_proxy", lambda: None)
    site = AppSite()
    script = "/" * 300_000
    dead = f"http://127.0.0.1:{refused_port}/gone.js"
    site.put("/", f"<title>A page</title><script src=/big.js></script><script src={dead}></script>")
    site.put("/big.js", script, "text/javascript")
    with site.serve() as origin:
        result = run(project(tmp_path, f"{origin}/", "    autoscroll: false\n"), tmp_path)
    assert result.exit_code == 0 and result.capture_dir is not None, result.message
    assert counted.bytes >= 0.8 * len(script)
    saved = {}
    for warc in (result.capture_dir / "data/web/archive").glob("*.warc.gz"):
        with warc.open("rb") as fh:
            for record in ArchiveIterator(fh):
                if record.rec_type == "response":
                    url = record.rec_headers.get_header("WARC-Target-URI")
                    address = record.rec_headers.get_header("WARC-IP-Address")
                    saved[url] = (address, record.content_stream().read())
    assert saved[f"{origin}/big.js"] == ("127.0.0.1", script.encode())
    skipped = next(result.capture_dir.rglob("skipped.tsv")).read_text(encoding="utf-8")
    assert f"{dead}" in skipped and "failed:net::ERR_CONNECTION_REFUSED" in skipped


def test_a_page_that_the_network_cut_is_no_capture_of_it(tmp_path: Path) -> None:
    """The browser shows the half that came, but there is nothing to record."""
    site = AppSite()
    for path in ("/", "/cut"):
        site.put(path, "<!DOCTYPE html><title>Long</title>" + "<p>more</p>" * 4000)
    site.breaks = {"/cut": 99}
    plain = "    screenshot: false\n    autoscroll: false\n"
    with site.serve() as origin:
        alone = run(project(tmp_path, f"{origin}/cut", plain), tmp_path)
        options = f"    urls: [{origin}/cut]\n{plain}"
        both = run(project(tmp_path, f"{origin}/", options), tmp_path)
    assert alone.exit_code == ExitCode.ERROR and "did not come whole" in (alone.message or "")
    assert both.exit_code == ExitCode.PARTIAL and both.manifest is not None, both.message
    whole, cut = both.manifest["coverage"]["pages"]
    assert "error" not in whole and "did not come whole" in cut["error"]
    assert both.manifest["stats"]["pages"] == 1


def test_fr_rec_02_secret_url_parameters_are_masked(tmp_path: Path, base_url: str) -> None:
    secret = "SECRET4242"
    options = "    autoscroll: false\n    dom_snapshot: true\n"
    result = run(project(tmp_path, f"{base_url}/js/go?token={secret}", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    data = result.capture_dir / "data"
    checked = 0
    for path in data.rglob("*"):
        if not path.is_file() or path.suffix in (".png", ".webp"):
            continue
        raw = path.read_bytes()
        content = gzip.decompress(raw) if path.name.endswith(".gz") else raw  # all members
        assert secret.encode() not in content, path
        checked += 1
    assert checked >= 6
    found = records(result.capture_dir)
    css = next(r for r in found if r["type"] == "request" and r["uri"].endswith("/style.css"))
    assert "token=<masked>" in css["headers"]["Referer"]
    # a URL with a secret works as a login: cookies are masked too (ADR-0016)
    assert result.manifest is not None
    assert "set-cookie" in result.manifest["environment"]["masked_headers"]


def test_fr_net_12_host_overrides(tmp_path: Path, base_url: str) -> None:
    port = base_url.rsplit(":", 1)[1]
    network = FAST + "  host_overrides:\n    archived.test: 127.0.0.1\n"
    url = f"http://archived.test:{port}/js/lite"
    result = run(project(tmp_path, url, "    autoscroll: false\n", network), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    page = next(r for r in records(result.capture_dir) if r["uri"] == url)
    assert page["type"] == "response" and b"\xd0\x9b" in page["body"]  # "Л" of the page text


def test_mobile_viewport(tmp_path: Path, base_url: str) -> None:
    options = "    viewport: mobile\n    autoscroll: false\n"
    result = run(project(tmp_path, f"{base_url}/js/plain", options), tmp_path)
    assert result.exit_code == 0, result.message
    assert result.manifest is not None
    assert "Mobile" in result.manifest["environment"]["user_agent"]


def test_options_are_validated() -> None:
    with pytest.raises(ValueError):
        WebPageBrowserOptions.model_validate({"viewport": "huge"})
    with pytest.raises(ValueError):
        WebPageBrowserOptions.model_validate({"urls": ["ftp://example.org/"]})
    assert WebPageBrowserOptions.model_validate({"viewport": "1920x1080"})


def test_assess_prefers_the_browser_for_pages() -> None:
    candidate = ResourceCandidate(
        candidate_id="cnd_1",
        resource_type="web.page",
        scope="page",
        canonical_url="https://example.org/a",
        confidence=0.6,
    )
    result = WebPageBrowser().assess(candidate)
    assert result.applicable and result.requires == ["browser"]
    assert result.score > WebSiteHttp().assess(candidate).score
