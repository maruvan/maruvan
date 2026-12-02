"""Unit tests of crawl rules: encodings (FR-CRW-03), lazy images (FR-CRW-05), ignore sets
(FR-CRW-04)."""

from __future__ import annotations

import codecs
import re

import pytest

from maruvan_strategies import ignoresets
from maruvan_strategies.encoding import css_encoding, encode_url, guess, html_encoding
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


def test_fr_crw_08_session_params() -> None:
    from maruvan_strategies.sessionids import is_session_param, strip_path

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
    from maruvan_strategies.seeds import expand, expand_all

    assert expand("http://a/p/{1..3}") == ["http://a/p/1", "http://a/p/2", "http://a/p/3"]
    assert expand("http://a/{08..10}") == ["http://a/08", "http://a/09", "http://a/10"]
    assert expand("http://a/{2..1}/{1..2}") == [
        "http://a/2/1",
        "http://a/2/2",
        "http://a/1/1",
        "http://a/1/2",
    ]
    with pytest.raises(UsageError):
        expand_all(["http://a/{1..1000000000}"], 10_000)  # refused before expanding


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
