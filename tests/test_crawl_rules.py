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
