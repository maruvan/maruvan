"""The pages of ``maruvan serve`` in a real browser: from a link to a capture that opens
without its source (AC-23), jobs (FR-UI-05, FR-JOB-14, FR-JOB-16), both languages and themes
(AC-15, FR-UI-06, FR-UI-07), errors (FR-UI-10) and accessibility (NFR-A11Y-01)."""

from __future__ import annotations

import contextlib
import datetime as dt
import re
import threading
from collections.abc import Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest
import trustme
from sqlalchemy import insert

import telegram_fixture as tg
from browser_fixture import browser_available, open_browser
from http_server import serve
from maruvan_cli.serve import Interface
from maruvan_cli.serve import detections as detections_module
from maruvan_core.catalog.db import utc_now
from maruvan_core.catalog.jobs import note
from maruvan_core.catalog.schema import jobs
from maruvan_core.detect import ProbeContext, detect_in
from maruvan_core.ids import new_id
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.registry import discover_detectors
from maruvan_core.view_texts import translate
from nextcloud_server import NextcloudConfig, ShareConfig, serve_nextcloud
from test_serve import ask, save, wait_for
from tls_server import Drop, https_server, https_site

pytestmark = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
AXE = Path(__file__).resolve().parent.parent / "ui/node_modules/axe-core/axe.min.js"
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]


class SlowSite(ThreadingHTTPServer):
    """A website whose pages after the first wait until the test lets them go."""

    daemon_threads = True

    def __init__(self, pages: int = 3) -> None:
        super().__init__(("127.0.0.1", 0), _SlowPage)
        links = "".join(f"<a href='/keeper-{'x' * n}.html'>{n}</a>" for n in range(1, pages))
        self.pages = {"/": f"<title>Lighthouse</title><h1>Lighthouse</h1>{links}"}
        for n in range(1, pages):
            words = " ".join(chr(97 + (n * k) % 26) * 5 for k in range(1, 40))
            self.pages[f"/keeper-{'x' * n}.html"] = f"<title>Keeper {n}</title><p>{words}</p>"
        self.go = threading.Event()
        self.url = f"http://127.0.0.1:{self.server_port}/"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self.go.set()
        self.shutdown()
        self.server_close()


class _SlowPage(BaseHTTPRequestHandler):
    server: SlowSite

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        text = self.server.pages.get(self.path)
        if self.path.startswith("/keeper"):
            self.server.go.wait(30)
        data = (text or "").encode()
        self.send_response(404 if text is None else 200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with contextlib.suppress(OSError):  # the capture was cancelled
            self.wfile.write(data)


@pytest.fixture
def site() -> Iterator[SlowSite]:
    server = SlowSite()
    yield server
    server.close()


@pytest.fixture
def interface(tmp_path: Path) -> Iterator[Interface]:
    with Interface(tmp_path / "storage", verify_every=0) as running:
        yield running


@pytest.fixture(scope="module")
def chromium() -> Iterator[Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = open_browser(playwright)
        yield browser
        browser.close()


@pytest.fixture
def page(chromium: Any, interface: Interface) -> Iterator[Any]:
    """The interface as the command opens it. It asks nobody but this computer, and nothing
    goes wrong in its code."""
    context = chromium.new_context(locale="en-GB", viewport={"width": 1200, "height": 900})
    page = context.new_page()
    broken: list[str] = []
    page.on("pageerror", lambda error: broken.append(str(error)))
    page.on("console", lambda line: broken.append(line.text) if "Refused" in line.text else None)
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.url))
    page.goto(interface.server.browser_url())
    # The page has its token now. A test that goes to another address before that loses it.
    page.get_by_role("heading", name="Save").wait_for()
    yield page
    context.close()
    assert broken == []
    elsewhere = [url for url in asked if not re.match(r"(http://127\.0\.0\.1:|data:|blob:)", url)]
    assert elsewhere == []


def axe(target: Any) -> Any:
    """What axe-core has to say about a page or a frame. Without it the test ends here as
    skipped: what it checked before still counts, because a failure comes first."""
    if not AXE.is_file():
        pytest.skip("axe-core is not installed: npm ci in ui/")
    target.evaluate(f"{AXE.read_text(encoding='utf-8')}; 0")
    return target.evaluate(
        "(tags) => Promise.race(["
        "axe.run(document, {iframes: false, runOnly: tags}).then((r) => r.violations"
        ".map((v) => `${v.id}: ${v.nodes.map((n) => n.html.slice(0, 200)).join(' | ')}`)),"
        "new Promise((done) => setTimeout(() => done('no answer from axe'), 15000))])",
        RULES,
    )


def choose(page: Any, link: str) -> Any:
    """Paste a link and wait for the ways to save it."""
    page.get_by_label("Link").fill(link)
    page.keyboard.press("Enter")
    ways = page.get_by_role("group", name="How to save it")
    ways.wait_for(timeout=30_000)
    return ways


def frame_with(page: Any, text: str) -> Any:
    """The frame of a frame that shows the saved content."""

    def look() -> Any:
        page.wait_for_timeout(50)
        for frame in page.frames[1:]:
            if frame.locator("body").count() and text in frame.locator("body").inner_text():
                return frame
        return None

    return wait_for(look, f"a frame with {text!r}")


def capture_page(page: Any, origin: str) -> Any:
    """The frame with the page around the capture."""

    def look() -> Any:
        page.wait_for_timeout(50)  # Playwright learns of frames only while it waits
        return next((frame for frame in page.frames if frame.url.startswith(origin)), None)

    frame = wait_for(look, "the page around the capture")
    frame.locator("h1").wait_for()
    return frame


# --- AC-23: save and look -----------------------------------------------------------------


def test_ac_23_a_website_from_the_link_to_the_capture(
    page: Any, interface: Interface, site: SlowSite
) -> None:
    from playwright.sync_api import expect

    ways = choose(page, site.url)
    ways.get_by_role("radio", name="Website copy (HTTP crawl)").check()
    expect(ways.get_by_text("Recommended")).to_be_visible()
    # the evidence is there, but not in the way (FR-DET-05)
    evidence = ways.get_by_text("How it was recognized").first  # of the way that is recommended
    expect(evidence).to_be_hidden()
    ways.get_by_text("Details").first.click()
    expect(evidence).to_be_visible()
    page.get_by_label("Title").fill("The lighthouse")
    page.get_by_role("button", name="Save", exact=True).click()

    expect(page.get_by_role("heading", level=1)).to_have_text("The lighthouse")
    expect(page.get_by_text("Running")).to_be_visible(timeout=20_000)
    expect(page.locator(".progress")).to_contain_text("Crawling", timeout=20_000)
    expect(page.get_by_role("link", name=re.compile("^Jobs ?1$"))).to_be_visible()
    site.go.set()

    expect(page.get_by_role("button", name="Save again")).to_be_visible(timeout=30_000)
    site.shutdown()
    site.server_close()  # nobody can look at the original any more
    page.reload()
    frame_with(page, "Lighthouse")
    expect(page.get_by_role("tabpanel")).to_be_visible()

    page.get_by_role("tab", name="Captures").click()
    expect(page.get_by_role("row", name=re.compile("Complete 3 pages"))).to_be_visible()
    page.get_by_role("link", name=re.compile("^Details: ")).click()
    expect(page.get_by_text("Everything that was to be saved is saved.")).to_be_visible()
    project = ask(interface, "GET", "/projects")[1]["projects"][0]
    capture = ask(interface, "GET", f"/captures/{project['latest']['capture_id']}")[1]
    expect(page.get_by_text(capture["manifest_sha256"]).first).to_be_visible()
    expect(page.get_by_text(capture["citation"]["text"], exact=True)).to_be_visible()


def test_ac_23_a_folder_with_files(page: Any) -> None:
    from playwright.sync_api import expect

    tree = {"reports": {"2026.txt": b"twelve"}, "read me.txt": b"hello"}
    config = NextcloudConfig({"AbCdEf123456": ShareConfig(tree, name="Archive")})
    with serve_nextcloud(config) as url:
        ways = choose(page, f"{url}/s/AbCdEf123456")
        ways.get_by_role("radio", name="Public share of Nextcloud or ownCloud").check()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("button", name="Save again")).to_be_visible(timeout=30_000)
    page.reload()
    files = page.locator(".stream")
    expect(files.get_by_role("link", name="read me.txt")).to_be_visible()
    files.get_by_role("link", name="reports").click()
    files.get_by_role("link", name="2026.txt").click()
    expect(page.get_by_role("region", name="The content of 2026.txt")).to_have_text("twelve")
    # the plain pages are still there, and open at the same file
    page.get_by_label("Show as").select_option("static")
    view = frame_with(page, "2026.txt")
    assert re.search(r"/files-1\.html#e-ent_\w+$", view.url)
    expect(view.get_by_text("read me.txt").first).to_be_visible()
    view.get_by_role("link", name="Overview").first.click()
    expect(frame_with(page, "Contents").get_by_role("link", name="Files").first).to_be_visible()


def test_fr_ui_03_a_way_that_needs_a_login_says_so(
    page: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playwright.sync_api import expect

    monkeypatch.setattr(_LocalTelegram, "address", f"https://t.me/{tg.CHANNEL}")
    monkeypatch.setattr(
        detections_module, "detect_in", partial(detect_in, detectors=[_LocalTelegram])
    )
    with serve() as url:
        ways = choose(page, f"{url}/{tg.CHANNEL}")
    expect(ways.get_by_role("radio", name=re.compile("without an account"))).to_be_checked()
    expect(ways.get_by_role("radio", name=re.compile("with an account"))).to_be_disabled()
    expect(ways.get_by_text("Needs a login, which is set up in the terminal")).to_be_visible()


class _LocalTelegram:
    """The channel of ``telegram_fixture`` on this computer. The real detector asks t.me."""

    id: ClassVar[str] = "telegram.local"
    priority: ClassVar[int] = 90
    generic: ClassVar[bool] = False
    address: ClassVar[str] = ""

    def match_url(self, url: str) -> float:
        return 1.0 if url.endswith(f"/{tg.CHANNEL}") else 0.0

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        return [
            ResourceCandidate(
                candidate_id="c1",
                resource_type="telegram.channel",
                scope="channel",
                canonical_url=self.address or url,
                title="Archive test",
                confidence=0.95,
                platform="telegram",
                evidence=["the test says so"],
                access={"level": "public"},
                attributes={"username": tg.CHANNEL, "preview": True},
            )
        ]


def test_ac_23_a_feed_of_messages(page: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.sync_api import expect

    detectors = [_LocalTelegram, *discover_detectors()]
    monkeypatch.setattr(detections_module, "detect_in", partial(detect_in, detectors=detectors))
    with serve() as url:
        ways = choose(page, f"{url}/{tg.CHANNEL}")
        ways.get_by_role("radio", name=re.compile("without an account")).check()
        page.get_by_label("Messages at most").fill("5")
        page.get_by_text("All settings of the strategy").click()
        page.get_by_label("page_delay").fill("0")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_text("Saving stopped at a limit")).to_be_visible(timeout=60_000)
    page.reload()
    feed = page.get_by_role("feed", name="Messages")
    expect(feed.get_by_role("article")).to_have_count(5)
    expect(feed.get_by_role("article").first).to_contain_text("Пост 45")
    page.get_by_label("Show as").select_option("static")
    frame_with(page, "Contents")


# --- jobs ---------------------------------------------------------------------------------


def test_fr_job_14_pause_continue_and_cancel(page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    site = SlowSite(pages=15)  # a second for each page: the run is stopped long before the end
    choose(page, site.url)
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_role("link", name=re.compile("^Jobs")).first.click()
    card = page.get_by_role("listitem").filter(has=page.get_by_role("heading", name="Lighthouse"))
    expect(card.locator(".progress")).to_contain_text("Crawling", timeout=20_000)
    card.get_by_role("button", name="Journal: Lighthouse").click()
    expect(card.get_by_role("region", name="Journal")).to_contain_text("crawling")
    card.get_by_role("button", name="Pause: Lighthouse").click()
    site.go.set()  # the run stops between two requests
    expect(card.get_by_text("Paused")).to_be_visible(timeout=20_000)
    expect(page.get_by_role("heading", name="Needs your attention")).to_be_visible()
    site.go.clear()
    card.get_by_role("button", name="Continue: Lighthouse").click()
    expect(card.get_by_text("Running")).to_be_visible(timeout=20_000)

    dialog = page.get_by_role("dialog", name="Cancel saving?")
    card.get_by_role("button", name="Cancel: Lighthouse").click()
    expect(dialog).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(card.get_by_role("button", name="Cancel: Lighthouse")).to_be_focused()
    card.get_by_role("button", name="Cancel: Lighthouse").click()
    expect(dialog.get_by_text(re.compile(r"^Saved so far: \d.* [kM]?B\.$"))).to_be_visible()
    dialog.get_by_role("button", name="Stop and move to the trash").click()
    site.go.set()
    expect(card.get_by_text("Cancelled")).to_be_visible(timeout=20_000)
    trash = wait_for(lambda: list((interface.root / "trash").glob("*")), "the partial capture")
    assert len(trash) == 1
    site.close()


def test_fr_ui_05_show_more_while_the_jobs_are_read_again(page: Any, interface: Interface) -> None:
    """The click does not stop the reading: the job that ended comes, and then the next page."""
    from playwright.sync_api import expect

    def ended(*names: str) -> list[str]:
        """Jobs of another process, the first one the newest."""
        now = utc_now()
        ids = [new_id("job") for _ in names]
        with interface.catalog.write() as conn:
            for back, (job_id, name) in enumerate(zip(ids, names, strict=True)):
                at = now - dt.timedelta(seconds=back)
                about = {"id": job_id, "kind": "capture", "project_name": name}
                times = {"created_at": at, "started_at": at, "finished_at": at}
                conn.execute(insert(jobs).values(**about, **times, state="completed"))
        return ids

    before = [f"job {n:02}" for n in range(55)]
    ended(*before)
    page.get_by_role("link", name=re.compile("^Jobs")).first.click()
    finished = page.get_by_role("region", name="Finished")
    names = finished.locator(".cards > li h3")
    expect(names).to_have_count(50)
    held: list[Any] = []
    asked: list[str] = []
    holding = True

    def answer(route: Any) -> None:
        if holding and "cursor=" not in route.request.url:
            held.append(route)
            return
        asked.append(route.request.url)
        route.continue_()

    first_page = re.compile(r"/jobs\?.*group=finished")
    page.route(first_page, answer)
    [new] = ended("the new job")
    with page.expect_request(first_page):
        note(interface.catalog, new, "info", "done")  # the server sees a job by its journal
    more = finished.get_by_role("button", name="Show more")
    more.click()
    expect(more).to_be_disabled()  # the click was taken
    assert asked == []
    holding = False
    for route in held:
        route.continue_()
    expect(names).to_have_count(56)
    assert names.all_inner_texts() == ["the new job", *before]
    expect(more).to_have_count(0)


def test_fr_job_16_a_limit_is_raised_on_the_page(page: Any, site: SlowSite) -> None:
    from playwright.sync_api import expect

    site.go.set()
    choose(page, site.url)
    page.get_by_label("Pages at most").fill("1")
    page.get_by_role("button", name="Save", exact=True).click()
    stopped = page.get_by_text("Saving stopped at a limit you can raise: the number of pages, 1")
    expect(stopped).to_be_visible(timeout=30_000)
    expect(page.get_by_label("New limit")).to_have_value("2")
    page.get_by_label("New limit").fill("1")
    page.get_by_role("button", name="Raise and continue").click()
    expect(page.get_by_role("alert")).to_contain_text("Something is wrong in the settings")
    page.get_by_label("New limit").fill("50")
    page.get_by_role("button", name="Raise and continue").click()
    expect(page.get_by_role("button", name="Save again")).to_be_visible(timeout=30_000)
    page.get_by_role("tab", name="Captures").click()
    expect(page.get_by_role("row", name=re.compile("Complete 3 pages"))).to_be_visible()


# --- errors (FR-UI-10) --------------------------------------------------------------------


def test_fr_ui_10_errors_say_what_to_do(page: Any, interface: Interface, site: SlowSite) -> None:
    from playwright.sync_api import expect

    def recognize(link: str) -> Any:
        page.get_by_label("Link").fill(link)
        page.keyboard.press("Enter")
        return page.get_by_role("alert")

    # Windows takes two seconds to refuse a connection, every time
    refused = recognize("http://127.0.0.1:1/")
    expect(refused).to_contain_text("The site cannot be reached", timeout=30_000)
    expect(recognize(f"{site.url}none")).to_contain_text("there is no such page")
    expect(recognize("ftp//nonsense")).to_contain_text("This is not a link")

    site.go.set()
    assert save(interface, site.url, name="lighthouse")["state"] == "completed"
    choose(page, site.url)
    page.get_by_label("Name of the folder").fill("lighthouse")
    page.get_by_role("button", name="Save", exact=True).click()
    taken = page.get_by_role("alert")
    expect(taken).to_contain_text("There is a project with this name")
    expect(taken.get_by_role("link", name="Open the project")).to_be_visible()
    taken.get_by_role("button", name="Name it lighthouse-2").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Lighthouse")
    expect(page.get_by_role("button", name="Save again")).to_be_visible(timeout=30_000)
    names = {p["name"] for p in ask(interface, "GET", "/projects")[1]["projects"]}
    assert names == {"lighthouse", "lighthouse-2"}

    page.goto(f"{interface.server.origin}/projects/prj_none")
    expect(page.get_by_role("alert")).to_contain_text("Not found")


@pytest.mark.parametrize("how", ["eof", "reset"])
def test_fr_det_08_a_dropped_connection_does_not_blame_the_certificate(
    page: Any, how: Drop
) -> None:
    """Going on without the check is offered only for a certificate that failed it."""
    from playwright.sync_api import expect

    without = page.get_by_role("button", name="Recognize without the check")
    said = page.get_by_role("alert")
    cert = trustme.CA().issue_cert("127.0.0.1")
    with https_server(cert, drops=1_000_000, how=how) as site:
        page.get_by_label("Link").fill(f"{site.url}/")
        page.keyboard.press("Enter")
        expect(said).to_contain_text("The connection to the site broke off", timeout=30_000)
        expect(said).to_contain_text("try again")
        expect(said).not_to_contain_text("certificate")
        expect(without).to_have_count(0)

        site.drops = 0  # the site answers again, and its certificate is of an unknown CA
        page.get_by_role("button", name="Recognize", exact=True).click()
        expect(said).to_contain_text("The certificate of the site is not valid", timeout=30_000)
        expect(without).to_be_visible()


def test_fr_net_03_an_untrusted_certificate_can_be_passed_by(page: Any) -> None:
    with https_site(trustme.CA().issue_cert("127.0.0.1")) as url:
        page.get_by_label("Link").fill(f"{url}/")
        page.keyboard.press("Enter")
        page.get_by_role("button", name="Recognize without the check").click(timeout=30_000)
        page.get_by_role("group", name="How to save it").wait_for(timeout=30_000)


def test_nfr_sec_01_a_page_without_the_key_has_nothing(chromium: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    context = chromium.new_context(locale="ru-RU")
    page = context.new_page()
    page.goto(f"{interface.server.origin}/library")
    expect(page.get_by_role("heading", level=1)).to_have_text("Откройте адрес из терминала")
    expect(page.get_by_text("maruvan serve", exact=True)).to_be_visible()
    # the right address works in the same tab, and the key does not stay in it
    page.goto(f"{interface.server.origin}/library#token={interface.server.token}")
    page.reload()
    expect(page.get_by_role("heading", level=1)).to_have_text("Library")
    assert interface.server.token not in page.url
    context.close()


def test_the_page_says_when_maruvan_is_gone(page: Any, interface: Interface) -> None:
    from playwright.sync_api import expect

    expect(page.get_by_role("heading", level=1)).to_have_text("Save")
    interface.close()
    expect(page.get_by_text("Maruvan does not answer. Check the terminal")).to_be_visible(
        timeout=15_000
    )


# --- languages, themes, accessibility -----------------------------------------------------


def test_fr_ui_06_fr_ui_07_language_and_theme_change_at_once(
    page: Any, interface: Interface, site: SlowSite
) -> None:
    from playwright.sync_api import expect

    def background() -> str:
        return str(page.evaluate("getComputedStyle(document.body).backgroundColor"))

    choose(page, site.url)
    page.get_by_label("Title").fill("My words")
    page.get_by_label("Language").select_option("ru")
    # the texts of the server change too, what the user typed stays
    expect(page.get_by_role("group", name="Как сохранить")).to_contain_text("Веб-копия сайта")
    expect(page.get_by_label("Название")).to_have_value("My words")
    expect(page.get_by_label("Описание")).to_have_value(f"Веб-сайт: {site.url}.")
    assert page.evaluate("document.documentElement.lang") == "ru"
    light = background()
    page.get_by_label("Тема").select_option("dark")
    wait_for(lambda: background() != light, "the dark theme")

    page.reload()
    expect(page.get_by_role("heading", level=1)).to_have_text("Сохранить")
    assert background() != light
    status = ask(interface, "GET", "/status")[1]
    assert (status["language"], status["theme"]) == ("ru", "dark")


@pytest.mark.parametrize(
    ("language", "way", "title", "save"),
    [
        ("hy", "Ինչպես պահել", "Կայքի պատճեն (HTTP շրջանցում)", "Պահել"),
        ("fr", "Comment l’enregistrer", "Copie du site (parcours HTTP)", "Enregistrer"),
        ("de", "Wie es gespeichert wird", "Kopie der Website (HTTP-Durchlauf)", "Speichern"),
    ],
)
def test_fr_ui_06_the_choice_card_speaks_the_language(
    page: Any, site: SlowSite, language: str, way: str, title: str, save: str
) -> None:
    """The texts of the strategies too, which come from the server (ADR-0048)."""
    from playwright.sync_api import expect

    choose(page, site.url)
    page.get_by_label("Language").select_option(language)
    ways = page.get_by_role("group", name=way)
    expect(ways).to_contain_text(title)
    assert page.evaluate("document.documentElement.lang") == language
    card = ways.inner_text()
    for english in ("Does not run JavaScript", "Website copy", "requests", "Recommended"):
        assert english not in card
    expect(page.get_by_role("button", name=save, exact=True)).to_be_visible()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_main_button_is_read_under_the_pointer(
    chromium: Any, interface: Interface, scheme: str
) -> None:
    context = chromium.new_context(locale="en-GB", color_scheme=scheme)
    try:
        page = context.new_page()
        page.goto(interface.server.browser_url())
        button = page.locator(".button.main").first
        button.wait_for()
        colours = "(one) => [getComputedStyle(one).backgroundColor, getComputedStyle(one).color]"
        before = button.evaluate(colours)
        button.hover()
        assert button.evaluate("(one) => one.matches(':hover:enabled')")
        assert button.evaluate(colours) == before
    finally:
        context.close()


def test_nfr_a11y_01_the_keyboard_is_enough(page: Any, interface: Interface, site: Any) -> None:
    from playwright.sync_api import expect

    site.go.set()
    save(interface, site.url)
    page.reload()
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    for _ in range(9):  # over the theme, the language, "Add or find" and five sections
        page.keyboard.press("Shift+Tab")
    skip = page.get_by_role("link", name="Skip to the content")
    expect(skip).to_be_focused()
    expect(skip).to_be_in_viewport()
    page.get_by_role("link", name="Library").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    page.get_by_role("link", name="Lighthouse").focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    page.get_by_role("tab", name="View").focus()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("tab", name="Captures")).to_be_focused()
    expect(page.get_by_role("tab", name="Captures")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("End")
    expect(page.get_by_role("tab", name="Settings")).to_be_focused()
    page.go_back()
    expect(page.get_by_role("tab", name="Captures")).to_have_attribute("aria-selected", "true")


@pytest.mark.skipif(not AXE.is_file(), reason="axe-core is not installed: npm ci in ui/")
@pytest.mark.parametrize(
    ("language", "theme"),
    [("en", "light"), ("ru", "dark"), ("hy", "light"), ("fr", "dark"), ("de", "light")],
)
def test_nfr_a11y_01_axe_finds_nothing(
    page: Any, interface: Interface, site: SlowSite, language: str, theme: str
) -> None:
    """WCAG 2.1 A and AA on every screen, which fits into the narrowest window that is promised
    (FR-UI-09). The saved content is not ours to judge."""
    page.set_viewport_size({"width": 1024, "height": 768})
    status, _ = ask(interface, "POST", "/preferences", {"language": language, "theme": theme})
    assert status == 200

    def check(where: str, frame: Any = None) -> None:
        assert axe(frame or page) == [], where
        if frame is None:
            assert page.evaluate("document.documentElement.scrollWidth") <= 1024, where

    origin = interface.server.origin
    page.goto(f"{origin}/")
    page.locator("#link").fill(site.url)
    page.keyboard.press("Enter")
    page.locator(".strategy").first.wait_for(timeout=30_000)
    page.evaluate("for (const lid of document.querySelectorAll('details')) lid.open = true")
    check("the choice card")
    page.locator("form button[type=submit]").last.click()
    page.wait_for_url("**/projects/**")
    page.locator(".progress").wait_for(timeout=20_000)
    check("a running project")
    page.goto(f"{origin}/jobs")
    page.locator(".progress").wait_for(timeout=20_000)
    page.locator("li.card button[aria-expanded]").click()
    page.locator(".journal").wait_for()
    check("a running job")
    page.locator("li.card .actions .actions button").nth(1).click()
    page.locator("dialog").wait_for()
    check("the question before cancelling")
    page.keyboard.press("Escape")
    site.go.set()
    wait_for(lambda: ask(interface, "GET", "/projects")[1]["projects"][0]["latest"], "the capture")
    page.goto(f"{origin}/library")
    page.locator("table").wait_for()
    check("the library")
    if language == "hy":  # Chrome would write the date in the language of the browser
        assert " թ. " in page.locator("table").inner_text()
    href = page.locator("table a").first.get_attribute("href")
    page.goto(f"{origin}{href}")
    page.locator("iframe").wait_for()
    shell = capture_page(page, f"{origin}/view/")
    check("a project")
    check("the page around the capture", shell)
    page.locator("select").last.select_option("static")
    plain = frame_with(page, translate("Contents", language))
    alone = page.context.new_page()  # its frame runs no scripts, those of axe included
    alone.goto(plain.url)
    check("the plain view", alone)
    for tab in ("captures", "details"):
        page.goto(f"{origin}{href}?tab={tab}")
        page.locator("table, dl").first.wait_for()
        check(tab)
