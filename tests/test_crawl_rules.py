"""Unit tests of crawl rules: encodings (FR-CRW-03), lazy images (FR-CRW-05), ignore sets
(FR-CRW-04)."""

from __future__ import annotations

import codecs
import re
import sqlite3
from pathlib import Path
from urllib.parse import unquote

import pytest

from maruvan_core.encoding import css_encoding, encode_url, guess, html_encoding
from maruvan_strategies import ignoresets
from maruvan_strategies.htmlparse import parse_html

RUSSIAN = "<p>Русский текст на странице без объявления кодировки, много слов подряд</p>"


@pytest.mark.parametrize(
    ("data", "content_type", "expected"),
    [
        (codecs.BOM_UTF8 + b"<meta charset=windows-1251>", "text/html; charset=koi8-r", "utf-8"),
        (b"<meta charset=windows-1251>", "text/html; charset=koi8-r", "koi8-r"),
        (b'<meta charset="windows-1251">', "text/html", "cp1251"),
        (b"<META HTTP-EQUIV='Content-Type' CONTENT='text/html; charset=KOI8-R'>", None, "koi8-r"),
        (b'<meta charset="utf-16">', None, "utf-8"),
        (b"<meta charset=latin1>", None, "cp1252"),
        (b"<meta charset=nonsense>" + "текст".encode(), None, "utf-8"),
        (RUSSIAN.encode("cp1251"), "text/html", "cp1251"),
        (RUSSIAN.encode("koi8_r"), "text/html", "koi8-r"),
        ("<p>Un été à la française, déjà vu</p>".encode("cp1252"), None, "cp1252"),
    ],
)
def test_fr_crw_03_html_encoding(data: bytes, content_type: str | None, expected: str) -> None:
    assert codecs.lookup(html_encoding(data, content_type)).name == codecs.lookup(expected).name


def test_fr_crw_03_override_wins() -> None:
    data = b"<meta charset=utf-8>" + "текст".encode("cp1251")
    assert html_encoding(data, "text/html; charset=utf-8", "windows-1251") == "cp1251"


def test_fr_crw_03_meta_after_prescan_is_ignored() -> None:
    data = b"<!--" + b" " * 2000 + b"--><meta charset=koi8-r>" + "текст".encode()
    assert html_encoding(data, None) == "utf-8"


def test_fr_crw_03_utf8_cut_at_sample_end() -> None:
    data = ("я" * 40_000).encode()[:65_535]
    assert guess(data) == "utf-8"


def test_fr_crw_03_css_encoding() -> None:
    assert css_encoding(b'@charset "windows-1251"; p{}', None) == "cp1251"
    assert css_encoding(b'@charset "windows-1251"; p{}', "text/css; charset=utf-8") == "utf-8"
    assert css_encoding(b"p{}", None) == "utf-8"


def test_fr_crw_03_encode_url() -> None:
    url = "http://example.org/путь/?q=привет&x=1"
    assert encode_url(url, "cp1251") == (
        "http://example.org/%D0%BF%D1%83%D1%82%D1%8C/?q=%EF%F0%E8%E2%E5%F2&x=1"
    )
    assert encode_url(url) == (
        "http://example.org/%D0%BF%D1%83%D1%82%D1%8C/?q=%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82&x=1"
    )
    # a character the encoding lacks becomes a numeric character reference
    assert encode_url("http://example.org/?q=€", "koi8_r") == "http://example.org/?q=%26%238364%3B"
    assert encode_url("http://example.org/a%20b?q=%E0") == "http://example.org/a%20b?q=%E0"
    assert encode_url("http://example.org/a b") == "http://example.org/a%20b"


def test_fr_crw_03_links_use_document_encoding() -> None:
    html = "<a href='/s?q=мир'>x</a><style>p{background:url(/фон.png?v=мир)}</style>"
    links = dict(parse_html(html, "http://example.org/", "koi8_r").links)
    assert "http://example.org/s?q=%CD%C9%D2" in links
    # URLs in CSS are UTF-8 whatever the document encoding
    assert "http://example.org/%D1%84%D0%BE%D0%BD.png?v=%D0%BC%D0%B8%D1%80" in links


def test_fr_crw_05_lazy_attributes() -> None:
    html = (
        "<img src='blank.gif' data-src='a.jpg' data-srcset='b.jpg 1x, c.jpg 2x'>"
        "<div data-bg='url(d.jpg)'></div><section data-bg='e.jpg'></section>"
        "<img data-original='f.jpg'><iframe data-lazy-src='g.html'></iframe>"
    )
    links = parse_html(html, "http://example.org/").links
    found = {url.rsplit("/", 1)[1] for url, kind in links if kind == "requisite"}
    assert found == {"blank.gif", "a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg", "g.html"}


def test_fr_crw_04_builtin_sets() -> None:
    assert {"global", "nosortedindex"} <= set(ignoresets.available())
    for name in ignoresets.available():
        item = ignoresets.load(name)
        assert item.id == name and item.source.startswith("https://") and item.patterns
        for pattern in item.patterns:
            re.compile(pattern.replace(ignoresets.SEED_HOST, "example\\.org"))


def test_fr_crw_04_rules_match() -> None:
    rules = ignoresets.IgnoreRules(["global", "nosortedindex"])
    rules.compile(["example.org", "www.example.org:8080"])
    assert rules.match("http://example.org/files/?C=N;O=D") == "nosortedindex"
    assert rules.match("http://example.org/files/?C=N;O=D&x=1") is None
    assert rules.match("http://example.org/wp-login.php?redirect_to=x") == "global"
    assert rules.match("http://www.example.org:8080/wp-admin/") == "global"
    # {seed_host} patterns apply only to the start hosts
    assert rules.match("http://other.org/wp-login.php?redirect_to=x") is None
    assert rules.match("http://example.org/css/css/css/a.css") == "global"
    assert rules.match("https://www.facebook.com/sharer.php?u=x") == "global"
    assert rules.match("http://example.org/news/2024/") is None


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        (r"^https?://a\.org/(x|y)$", True),
        (r"^https?://a\.org/[|(]+x", True),
        (r"^https?://a\.org/[]|]x", True),
        (r"^https?://a\.org/[^]|]x", True),
        (r"^https?://a\.org/[\]|]x", True),
        (r"^https?://a\.org/\(\|x", True),
        (r"^https?://a\.org/|/login$", False),
        (r"^https?://a\.org/[(]|/login$", False),
        (r"^(https?://a\.org/)|/login$", False),
        (r"/login$", False),
        (r"\^x", False),
    ],
)
def test_fr_crw_04_patterns_for_the_start_of_a_url(pattern: str, expected: bool) -> None:
    re.compile(pattern)
    assert ignoresets._at_start(pattern) is expected


def test_fr_crw_04_patterns_kept_apart_say_the_same() -> None:
    """Patterns for the start are not searched for: every URL gets the answer of one search."""
    mine = ignoresets.IgnoreSet("mine", "", "", (r"^http://a\.org/|/login$", r"^http://b\.org/x"))
    sets = [*(ignoresets.load(name) for name in ignoresets.available()), mine]
    urls = [
        "http://a.org/x",
        "http://c.org/login",
        "http://c.org/?to=http://b.org/x",
        "http://b.org/x",
        "http://example.org/wp-login.php?redirect_to=x",
        "http://example.org/a?u=https://www.facebook.com/sharer.php?u=x",
        "https://www.facebook.com/sharer.php?u=x",
        "http://example.org/css/css/css/a.css",
        "http://example.org/%25252525",
        "http://example.org/%2577p-login.php?redirect_to=x",
        "http://example.org/files/?C=N;O=D",
        "http://example.org/login.php?do=x",
        "https://www.reddit.com/login?dest=x",
        "https://twitter.com/share?url=http://example.org/",
        "http://example.org/index.php?title=%D0%A1%D0%BB%D1%83%D0%B6%D0%B5%D0%B1%D0%BD%D0%B0%D1%8F:X",
        "http://example.org/news/2024/",
    ]
    found = set()
    for item in sets:
        rules = ignoresets.IgnoreRules([item])
        rules.compile(["example.org"])
        whole = re.compile(
            "|".join(
                f"(?:{p.replace(ignoresets.SEED_HOST, 'example[.]org')})" for p in item.patterns
            )
        )
        for url in urls:
            expected = any(whole.search(text) for text in (url, unquote(url)))
            assert (rules.match(url) == item.id) is expected, (item.id, url)
            if expected:
                found.add(item.id)
    assert {"mine", "global", "nosortedindex", "forums"} <= found


# --- FR-CRW-07, FR-CRW-08, FR-CRW-11 -----------------------------------------------------


def test_fr_crw_07_type_filter() -> None:
    from maruvan_strategies.filetypes import TypeFilter, check_rule

    skip = TypeFilter(["video", "image/*", ".iso"], [])
    assert skip.by_url("http://a/films/x.MP4?y=1") == "skip_type:video"
    assert skip.by_url("http://a/disk.iso") == "skip_type:.iso"
    assert skip.by_url("http://a/photo.jpg") == "skip_type:image/*"
    assert skip.by_url("http://a/page") is None and skip.by_url("http://a/doc.pdf") is None
    assert skip.by_mime("video/webm") == "skip_type:video"
    assert skip.by_mime("text/html") is None
    accept = TypeFilter([], ["application/pdf", ".csv"])
    assert accept.by_url("http://a/x.png") == "accept_types"
    assert accept.by_url("http://a/x.pdf") is None and accept.by_url("http://a/data.csv") is None
    assert accept.by_url("http://a/index.html") is None and accept.by_url("http://a/x") is None
    assert accept.by_mime("image/png") == "accept_types"
    assert accept.by_mime("text/csv") is None and accept.by_mime("text/html") is None
    with pytest.raises(ValueError):
        check_rule("videos")


def test_fr_crw_07_categories_do_not_overlap() -> None:
    from maruvan_strategies.filetypes import CATEGORIES, category_of_ext, category_of_mime

    extensions = [ext for _, exts in CATEGORIES.values() for ext in exts]
    assert len(extensions) == len(set(extensions))
    assert category_of_mime("image/vnd.djvu") == "document"  # not an image
    assert category_of_mime("image/png") == "image"
    assert category_of_mime("font/woff2") == "font" and category_of_mime("text/css") == "stylesheet"
    assert category_of_mime("text/javascript") == "script"
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert category_of_mime(docx) == "document"
    assert category_of_ext("djvu") == "document" and category_of_ext("woff2") == "font"
    assert category_of_mime("application/octet-stream") is None and category_of_ext("php") is None


def test_fr_crw_07_type_filter_by_class() -> None:
    from maruvan_strategies.filetypes import TypeFilter

    skip = TypeFilter(["image", "script"], [])
    # a URL without an extension is judged by the class its tag gives (FR-CRW-18)
    assert skip.by_url("http://a/img?id=1", "image") == "skip_type:image"
    assert skip.by_url("http://a/loader", "script") == "skip_type:script"
    assert skip.by_url("http://a/x.png") == "skip_type:image"
    assert skip.by_url("http://a/scan.djvu") is None  # a document, though image/vnd.djvu
    assert skip.by_mime("image/vnd.djvu") is None and skip.by_mime("image/gif") == "skip_type:image"
    # a MIME rule that covers only part of a category waits for Content-Type
    assert TypeFilter(["image/png"], []).by_url("http://a/img?id=1", "image") is None
    assert TypeFilter(["image/*"], []).by_url("http://a/img", "image") == "skip_type:image/*"

    text = TypeFilter([], ["document"])
    assert text.by_url("http://a/img?id=1", "image") == "accept_types"
    assert text.by_url("http://a/font", "font") == "accept_types"
    assert text.by_url("http://a/x.woff2") == "accept_types"
    assert text.by_url("http://a/frame", "frame") is None
    assert text.by_url("http://a/next", "page") is None and text.by_url("http://a/x") is None
    assert text.by_url("http://a/report.docx") is None
    fonts = TypeFilter([], ["font/*"])
    assert fonts.by_url("http://a/x.woff2") is None and fonts.by_url("http://a/f", "font") is None
    # a generic Content-Type is judged by the extension of the URL
    assert text.by_mime("application/octet-stream", "http://a/scan.pdf") is None
    assert text.by_mime("application/octet-stream", "http://a/x.png") == "accept_types"
    assert text.by_mime("application/octet-stream", "http://a/blob") == "accept_types"
    assert TypeFilter(["video"], []).by_mime("application/octet-stream", "http://a/m.mp4") == (
        "skip_type:video"
    )


# --- FR-CRW-18, FR-CRW-19 -------------------------------------------------------------------


def test_fr_crw_18_url_classes() -> None:
    from maruvan_strategies.filetypes import url_class

    html = (
        "<link rel=stylesheet href=/s><link rel=icon href=/i><link rel=preload as=font href=/f>"
        "<link rel=modulepreload href=/m><link rel=manifest href=/manifest>"
        "<script src=/js></script><img src=/img srcset='/small 1x'><iframe src=/frame></iframe>"
        "<iframe data-src=/lazy-frame></iframe><video src=/v poster=/poster><source src=/v2>"
        "</video><audio><source src=/a2></audio><picture><source srcset=/p></picture>"
        "<a href=/page>p</a><a href=/report.pdf>r</a><a href=/photo.JPG>j</a><embed src=/e>"
    )
    page = parse_html(html, "http://a/")
    kinds = dict(page.links)
    classes = {
        url.removeprefix("http://a"): url_class(url, kind, page.hints.get(url))
        for url, kind in kinds.items()
    }
    assert classes == {
        "/s": "stylesheet",
        "/i": "image",
        "/f": "font",
        "/m": "script",
        "/manifest": "other",
        "/js": "script",
        "/img": "image",
        "/small": "image",
        "/frame": "frame",
        "/lazy-frame": "frame",
        "/v": "video",
        "/poster": "image",
        "/v2": "video",
        "/a2": "audio",
        "/p": "image",
        "/page": "page",
        "/report.pdf": "document",
        "/photo.JPG": "image",
        "/e": "other",
    }
    # the extension wins over the tag: a PDF in a frame is a document
    assert url_class("http://a/doc.pdf", "requisite", "frame") == "document"


def test_fr_crw_18_19_options() -> None:
    from pydantic import ValidationError

    from maruvan_strategies.filetypes import URL_CLASSES
    from maruvan_strategies.web_site_http import CONTENT_ORDER, WebSiteHttpOptions

    default = WebSiteHttpOptions()
    assert default.queue_order() == "replay" and default.effective_accept_types() == []
    text = WebSiteHttpOptions(goal="text")
    assert text.queue_order() == list(CONTENT_ORDER)
    assert text.effective_accept_types() == ["document"]
    assert WebSiteHttpOptions(goal="pages").effective_accept_types() == ["text/html"]
    assert WebSiteHttpOptions(goal="content").effective_accept_types() == []
    # explicit options win over the goal
    own = WebSiteHttpOptions(goal="text", priority=["document", "page"], accept_types=[".pdf"])
    assert own.queue_order() == ["document", "page"] and own.effective_accept_types() == [".pdf"]
    assert WebSiteHttpOptions(goal="content", priority="replay").queue_order() == "replay"
    again = WebSiteHttpOptions.model_validate(own.model_dump())
    assert again.queue_order() == ["document", "page"]
    # every URL class is named in the description that describe gives to agents
    description = WebSiteHttpOptions.model_json_schema()["properties"]["priority"]["description"]
    assert all(name in description for name in URL_CLASSES)
    for bad in (["page", "pictures"], ["page", "page"], [], "fast"):
        with pytest.raises(ValidationError):
            WebSiteHttpOptions(priority=bad)
    with pytest.raises(ValidationError):
        WebSiteHttpOptions(goal="everything")


def test_fr_crw_18_queue_of_an_earlier_version_is_ranked(tmp_path: Path) -> None:
    """A frontier of 0.1.0 has no classes: it continues in the order of priority."""
    from maruvan_strategies.web_site_http import Frontier

    for order, first in ((None, "http://a/style.css"), ({"page": 0}, "http://a/p")):
        path = tmp_path / f"frontier-{first.rsplit('/', 1)[1]}.sqlite"
        db = sqlite3.connect(path)
        db.execute(
            "CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT UNIQUE, kind TEXT,"
            " depth INTEGER, via TEXT, state TEXT DEFAULT 'queued', reason TEXT)"
        )
        db.executemany(
            "INSERT INTO urls (url, kind, depth) VALUES (?, ?, 0)",
            [("http://a/p", "page"), ("http://a/style.css", "requisite")],
        )
        db.commit()
        db.close()
        frontier = Frontier(path)
        frontier.rerank(order)
        item = frontier.take(0.0)
        assert item is not None and item.url == first
        assert item.cls == ("other" if item.kind == "requisite" else "page")
        frontier.close()


def test_fr_crw_08_session_params() -> None:
    from maruvan_core.sessionids import is_session_param, strip_path

    assert is_session_param("JSESSIONID", "anything")
    assert is_session_param("PHPSESSID", "0123456789abcdef0123456789")
    assert is_session_param("sid", "0123456789ABCDEF0123456789abcdef")
    assert not is_session_param("sid", "5")  # a short sid of a site stays
    assert is_session_param("ASPSESSIONIDQQGGGNCG", "LBEAJHFDOFNFJJIHFAGAEBMM")
    assert is_session_param("CFID", "1234") and is_session_param("osCsid", "a" * 26)
    assert not is_session_param("page", "2")
    assert strip_path("/a;jsessionid=XYZ/b;JSESSIONID=1") == "/a/b"


def test_fr_crw_11_ranges() -> None:
    from maruvan_core.errors import UsageError
    from maruvan_strategies.seeds import check_count, expand

    assert list(expand("http://a/p/{1..3}")) == ["http://a/p/1", "http://a/p/2", "http://a/p/3"]
    assert list(expand("http://a/{08..10}")) == ["http://a/08", "http://a/09", "http://a/10"]
    assert list(expand("http://a/{2..1}/{1..2}")) == [
        "http://a/2/1",
        "http://a/2/2",
        "http://a/1/1",
        "http://a/1/2",
    ]
    with pytest.raises(UsageError):
        check_count(["http://a/{1..1000000000}"], 10_000)  # refused before expanding


# --- FR-CRW-13, FR-CRW-14, FR-CRW-04 (plugins), FR-CRW-15 --------------------------------


def test_fr_crw_13_fingerprint() -> None:
    from maruvan_strategies.dupes import fingerprint

    def day(n: int, token: str) -> str:
        return (
            f"<html><!-- built {n} --><script>var t={n}</script><body>"
            f"<a href='/cal?d={n}'>me</a><input type=hidden name=csrf value={token}>"
            f"<p>No events on 2024-05-{n:02d}, session {token}</p></body></html>"
        )

    first = fingerprint(day(1, "a" * 32), "http://s/cal?d=1")
    assert first == fingerprint(day(2, "b" * 32), "http://s/cal?d=2")
    assert first != fingerprint(day(1, "a" * 32).replace("No events", "A concert"), "http://s/")
    assert fingerprint("<title>Index of /files</title>", "http://s/files/") is None


def test_fr_crw_14_js_urls() -> None:
    from maruvan_strategies.htmlparse import js_urls, parse_html

    script = (
        'a="/img/logo.png"; b=\'/news/item.html?id=1\'; c="/api/items"; d=`${x}/a.png`;'
        'e="https://site.org/page"; f="\\/static\\/app.css"; g=\'/re/g(x).js\'; h="/";'
        'i="//cdn.org/f.woff2"; j=/ab/g;'
    )
    assert js_urls(script) == [
        ("/img/logo.png", "requisite"),
        ("/news/item.html?id=1", "page"),
        ("https://site.org/page", "page"),
        ("/static/app.css", "requisite"),
        ("//cdn.org/f.woff2", "requisite"),
    ]
    page = parse_html(
        "<script>x='/a.png'</script><script src='b.js'></script>"
        '<script type=\'application/ld+json\'>{"u": "/c.png"}</script>',
        "http://s/",
    )
    assert page.scripts == ["x='/a.png'"]


def test_fr_crw_04_russian_mediawiki_and_all_sets() -> None:
    from urllib.parse import quote

    rules = ignoresets.IgnoreRules(["mediawiki"])
    rules.compile(["ru.wiki.org"])
    login = "http://ru.wiki.org/index.php?title=" + quote("Служебная:Вход")
    assert rules.match(login) == "mediawiki"
    assert rules.match("http://ru.wiki.org/wiki/Special:UserLogin?x=1") == "mediawiki"
    assert rules.match("http://ru.wiki.org/wiki/" + quote("Заглавная_страница")) is None
    expected = {"forums", "reddit", "imdb", "coppermine", "noonion", "meetupeverywhere"}
    assert expected <= set(ignoresets.available())


def test_fr_crw_04_sets_from_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    class EntryPoint:
        name = "acme"

        def load(self) -> object:
            return lambda: [{"id": "acme", "source": "acme plugin", "patterns": ["/acme-trap/"]}]

    class Broken:
        name = "broken"

        def load(self) -> object:
            raise ImportError("missing module")

    monkeypatch.setattr(ignoresets, "entry_points", lambda group: [EntryPoint(), Broken()])
    ignoresets._plugins.cache_clear()
    ignoresets.load.cache_clear()
    try:
        assert "acme" in ignoresets.available()
        rules = ignoresets.IgnoreRules(["acme"])
        rules.compile(["a.org"])
        assert rules.match("http://a.org/acme-trap/1") == "acme"
    finally:
        ignoresets._plugins.cache_clear()
        ignoresets.load.cache_clear()


def test_fr_crw_15_hook_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from maruvan_core import registry
    from maruvan_core.plugin_api import CrawlHook

    class Good(CrawlHook):
        pass

    class EntryPoint:
        def __init__(self, name: str, obj: object) -> None:
            self.name, self.obj = name, obj

        def load(self) -> object:
            return self.obj

    monkeypatch.setattr(
        registry,
        "entry_points",
        lambda group: [EntryPoint("good", Good), EntryPoint("bad", object)],
    )
    with pytest.warns(UserWarning, match="not a CrawlHook"):
        assert registry.discover_crawl_hooks() == {"good": Good}
