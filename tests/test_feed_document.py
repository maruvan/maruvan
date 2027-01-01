"""RSS and Atom documents as data (ADR-0058, FR-STR-02)."""

from __future__ import annotations

from typing import Any

import pytest

from maruvan_strategies.feed.document import (
    Document,
    Medium,
    NotAFeed,
    Person,
    looks_like_feed,
    parse_feed,
    read_date,
)

AT = "https://example.org/blog/feed"
SPACES = (
    'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
    'xmlns:media="http://search.yahoo.com/mrss/" '
    'xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'
)


def rss(items: str, channel: str = "", spaces: str = SPACES) -> Document:
    text = f"<rss version='2.0' {spaces}><channel><title>T</title>{channel}{items}</channel></rss>"
    return parse_feed(text.encode(), None, AT)


def atom(entries: str, head: str = "") -> Document:
    text = f"<feed xmlns='http://www.w3.org/2005/Atom'><title>T</title>{head}{entries}</feed>"
    return parse_feed(text.encode(), None, AT)


def media(document: Document) -> list[Medium]:
    [entry] = document.entries
    return list(entry.media)


# --- formats ---------------------------------------------------------------------------------


def test_rss_2_0() -> None:
    feed = rss(
        "<item><title>A &lt;b&gt;bold&lt;/b&gt; one</title><link>/a</link>"
        "<guid isPermaLink='false'>1</guid><pubDate>Mon, 05 Jan 2026 10:00:00 +0300</pubDate>"
        "<author>ann@example.org (Ann Lee)</author><category>News</category>"
        "<category>News</category><category>Radio</category>"
        "<description>Short</description>"
        "<content:encoded><![CDATA[<p>Full &amp; long</p>]]></content:encoded></item>",
        "<link>https://example.org/</link><description>About</description>"
        "<language>en</language><generator>WordPress</generator>",
    )
    assert (feed.format, feed.title, feed.url, feed.lang) == (
        *("rss 2.0", "T", "https://example.org/", "en"),
    )
    assert feed.extra == {"generator": "WordPress"}
    assert feed.description and (feed.description.source, feed.description.html) == ("About", False)
    [entry] = feed.entries
    assert (entry.native_id, entry.url, entry.title) == ("1", "https://example.org/a", "A bold one")
    assert entry.created_at == "2026-01-05T07:00:00Z"
    assert entry.author == Person("ann@example.org", "Ann Lee")
    assert entry.categories == ("News", "Radio")
    assert entry.content and entry.content.source == "<p>Full &amp; long</p>"
    assert entry.summary and entry.summary.source == "Short"
    assert feed.problem is None and feed.older is None and not feed.podcast


def test_rss_1_0_has_its_items_beside_the_channel() -> None:
    text = (
        "<rdf:RDF xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#' "
        "xmlns='http://purl.org/rss/1.0/' xmlns:dc='http://purl.org/dc/elements/1.1/'>"
        "<channel rdf:about='https://example.org/'><title>Old</title>"
        "<link>https://example.org/</link><description>d</description></channel>"
        "<image><url>/logo.png</url></image>"
        "<item rdf:about='https://example.org/1'><title>One</title>"
        "<link>https://example.org/1</link><dc:date>2026-01-02T03:04:05+01:00</dc:date>"
        "<dc:creator>Ann</dc:creator><dc:subject>s</dc:subject></item></rdf:RDF>"
    )
    feed = parse_feed(text.encode(), None, AT)
    assert (feed.format, feed.title) == ("rss 1.0", "Old")
    assert feed.image == Medium("https://example.org/logo.png", picture=True)
    [entry] = feed.entries
    assert entry.native_id == "https://example.org/1"
    assert entry.created_at == "2026-01-02T02:04:05Z"
    assert (entry.author, entry.categories) == (Person(None, "Ann"), ("s",))


def test_atom_1_0() -> None:
    feed = atom(
        "<entry><id>tag:example.org,2026:1</id><title type='html'>A &amp;amp; B</title>"
        "<link rel='enclosure' href='1.ogg' type='audio/ogg' length='5' title='Sound'/>"
        "<link href='one'/><updated>2026-02-02T00:00:00Z</updated>"
        "<published>2026-02-01T00:00:00Z</published>"
        "<category term='t' label='Topic'/><summary>Short</summary>"
        "<content type='xhtml'><div xmlns='http://www.w3.org/1999/xhtml'>"
        "<p>Hi<br/>x &lt; y</p></div></content></entry>",
        "<link href='/'/><link rel='self' href='feed'/><subtitle>About</subtitle>"
        "<author><name>Ann</name></author><logo>logo.png</logo>",
    )
    assert (feed.format, feed.url) == ("atom 1.0", "https://example.org/")
    assert feed.image == Medium("https://example.org/blog/logo.png", picture=True)
    [entry] = feed.entries
    assert entry.title == "A & B" and entry.url == "https://example.org/blog/one"
    assert (entry.created_at, entry.edited_at) == ("2026-02-01T00:00:00Z", "2026-02-02T00:00:00Z")
    assert entry.author == Person(None, "Ann")  # of the feed
    assert entry.categories == ("Topic",)
    assert entry.content and entry.content.source == "<div><p>Hi<br>x &lt; y</p></div>"
    assert entry.summary and not entry.summary.html
    assert entry.media == (Medium("https://example.org/blog/1.ogg", "audio/ogg", 5, "Sound"),)
    assert feed.podcast


def test_atom_0_3() -> None:
    text = (
        "<feed version='0.3' xmlns='http://purl.org/atom/ns#'><title>Old</title>"
        "<tagline>About</tagline><entry><id>1</id><title>One</title>"
        "<link rel='alternate' type='text/html' href='https://example.org/1'/>"
        "<issued>2004-01-01T00:00:00Z</issued><modified>2004-01-02T00:00:00Z</modified>"
        "<content type='text/html' mode='escaped'>&lt;p&gt;x&lt;/p&gt;</content></entry></feed>"
    )
    feed = parse_feed(text.encode(), None, AT)
    assert feed.format == "atom 0.3" and feed.description is not None
    [entry] = feed.entries
    assert (entry.url, entry.created_at) == ("https://example.org/1", "2004-01-01T00:00:00Z")
    assert entry.edited_at == "2004-01-02T00:00:00Z"
    assert entry.content and (entry.content.source, entry.content.html) == ("<p>x</p>", True)


@pytest.mark.parametrize(
    ("value", "date"),
    [
        ("Tue, 6 Jan 26 10:00 EST", "2026-01-06T15:00:00Z"),
        ("Mon, 05 Jan 2026 10:00:00", "2026-01-05T10:00:00Z"),
        ("2026-01-02", "2026-01-02T00:00:00Z"),
        ("2026-01-02 10:11", "2026-01-02T10:11:00Z"),
        ("2026-01-02T10:11:12.345+03:00", "2026-01-02T07:11:12Z"),
        ("2026-13-01T00:00:00Z", None),
        ("0001-01-01T00:00:00+05:00", None),
        ("yesterday", None),
        ("", None),
    ],
)
def test_dates(value: str, date: str | None) -> None:
    assert read_date(value) == date


def test_a_date_that_cannot_be_read_is_kept() -> None:
    [entry] = rss("<item><guid>1</guid><pubDate>вчера</pubDate></item>").entries
    assert entry.created_at is None and entry.extra["date"] == "вчера"


# --- what is not well-formed -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "item", "title"),
    [
        ("", "<title>Q & A</title>", "Q & A"),
        ("", "<title>a&nbsp;b &copy; &unknown;</title>", "a b © &unknown;"),
        ("", "<title>x\x07&#8;y</title>", "xy"),
        ("", "<title>x</title><itunes:image href='/c.png'/>", "x"),
        ("\n<br />Warning: include()\n<?xml version='1.0'?>", "<title>x</title>", "x"),
        ("<?xml version='1.0'?><!-- a --><?xml-stylesheet href='a'?>", "<title>x</title>", "x"),
    ],
)
def test_what_has_one_meaning_is_repaired(before: str, item: str, title: str) -> None:
    text = f"{before}<rss version='2.0'><channel><item>{item}</item></channel></rss>"
    assert looks_like_feed(text.encode())
    feed = parse_feed(text.encode(), None, AT)
    assert feed.problem is None
    assert [entry.title for entry in feed.entries] == [title]


@pytest.mark.parametrize(
    "end", ["<item><title>cut", "<item><title>wrong</item></channel></rss>", "<item><a b></a>"]
)
def test_a_broken_document_gives_the_entries_before_the_error(end: str) -> None:
    text = "<rss><channel><title>T</title><item><guid>1</guid></item><item><guid>2</guid></item>"
    feed = parse_feed((text + end).encode(), None, AT)
    assert [entry.native_id for entry in feed.entries] == ["1", "2"]
    assert feed.title == "T" and feed.problem


@pytest.mark.parametrize(
    ("encoding", "declared", "header"),
    [
        ("windows-1251", "windows-1251", None),
        ("windows-1251", None, "text/xml; charset=windows-1251"),
        ("utf-8", "windows-1251", None),  # wrong, as it often is
        ("utf-8", None, "text/xml; charset=iso-8859-1"),
        ("utf-16", "utf-16", None),
    ],
)
def test_encodings(encoding: str, declared: str | None, header: str | None) -> None:
    declaration = f"<?xml version='1.0' encoding='{declared}'?>" if declared else ""
    text = f"{declaration}<rss><channel><title>Новости</title></channel></rss>"
    assert parse_feed(text.encode(encoding), header, AT).title == "Новости"


def test_a_doctype_is_never_expanded() -> None:
    text = (
        "<?xml version='1.0'?><!DOCTYPE rss [<!ENTITY a 'aaaa'><!ENTITY b '&a;&a;'>"
        "<!ENTITY f SYSTEM 'file:///etc/passwd'>]>"
        "<rss><channel><title>x &b; &f;</title></channel></rss>"
    )
    assert parse_feed(text.encode(), None, AT).title == "x &b; &f;"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"<!DOCTYPE html><html><body>feed</body></html>", "it is an HTML page"),
        (b"", "it is empty"),
        (b'{"items": []}', "it is not XML"),
        (b"<?xml version='1.0'?><urlset><url/></urlset>", "its first element is <urlset>"),
        (b"<feed><price/></feed>", "its first element is <feed>"),
    ],
)
def test_other_documents(body: bytes, reason: str) -> None:
    assert not looks_like_feed(body)
    with pytest.raises(NotAFeed) as found:
        parse_feed(body, None, AT)
    assert str(found.value) == reason


# --- files -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("inside", "expected"),
    [
        (
            "<enclosure url='/a b.mp3' length='0' type='audio/mpeg'/>",
            [Medium("https://example.org/a%20b.mp3", "audio/mpeg")],
        ),
        (  # each address once, the enclosure says more of it
            "<enclosure url='/a.mp3' length='7' type='audio/mpeg'/><media:content url='/a.mp3'/>"
            "<itunes:image href='/c.png'/>",
            [
                Medium("https://example.org/a.mp3", "audio/mpeg", 7),
                Medium("https://example.org/c.png", picture=True),
            ],
        ),
        (  # one of the forms of the same film
            "<media:group><media:content url='/s.mp4' width='320' type='video/mp4'/>"
            "<media:content url='/l.mp4' width='1280' type='video/mp4' fileSize='9'/>"
            "<media:title>Film</media:title><media:thumbnail url='/t.jpg'/></media:group>",
            [
                Medium("https://example.org/l.mp4", "video/mp4", 9),
                Medium("https://example.org/t.jpg", picture=True),
            ],
        ),
        (  # a player is not the film
            "<media:content url='/p' type='application/x-shockwave-flash'/>"
            "<enclosure url='ftp://example.org/a' type='audio/mpeg'/>"
            "<enclosure url='' type='audio/mpeg'/>",
            [],
        ),
        (
            "<media:content url='/p.jpg' medium='image'><media:title>P</media:title>"
            "</media:content>",
            [Medium("https://example.org/p.jpg", "image/*", None, "P")],
        ),
    ],
)
def test_files_of_an_entry(inside: str, expected: list[Medium]) -> None:
    assert media(rss(f"<item><guid>1</guid>{inside}</item>")) == expected


def test_a_youtube_feed_has_its_text_in_a_group() -> None:
    text = (
        "<feed xmlns='http://www.w3.org/2005/Atom' xmlns:media='http://search.yahoo.com/mrss/'>"
        "<entry><id>yt:video:1</id><title>Film</title><media:group>"
        "<media:content url='https://example.org/v/1' type='application/x-shockwave-flash'/>"
        "<media:thumbnail url='https://example.org/1.jpg'/>"
        "<media:description>What it is\nabout</media:description></media:group></entry></feed>"
    )
    feed = parse_feed(text.encode(), None, AT)
    [entry] = feed.entries
    assert entry.content and entry.content.source == "What it is\nabout"
    assert entry.media == (Medium("https://example.org/1.jpg", picture=True),)


# --- pages and ids ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("links", "older"),
    [
        ("<link rel='next' href='?page=2'/>", f"{AT}?page=2"),
        ("<link rel='prev-archive' href='/2025'/>", "https://example.org/2025"),
        ("<link rel='previous' href='/newer'/><link rel='last' href='/9'/>", None),
        ("<link rel='next' href='javascript:x'/>", None),
    ],
)
def test_rfc_5005_the_page_with_older_entries(links: str, older: str | None) -> None:
    assert atom("", links).older == older


def ids(*items: str) -> list[Any]:
    return [
        entry.native_id for entry in rss("".join(f"<item>{one}</item>" for one in items)).entries
    ]


def test_ids_of_entries() -> None:
    assert ids("<guid>1</guid><link>/a</link>", "<link>/b</link>") == ["1", "https://example.org/b"]
    # a guid that several entries have names none of them
    same = "<guid>x</guid>"
    assert ids(f"{same}<link>/a</link>", f"{same}<link>/b</link>") == [
        *("https://example.org/a", "https://example.org/b"),
    ]
    site = f"{same}<link>/</link>"
    found = ids(f"{site}<title>1</title>", f"{site}<title>2</title>", f"{site}<title>2</title>")
    assert found[0] != found[1] == found[2] and found[0].startswith("sha256:")
    [first, second] = ids("<title>1</title>", "<title>2</title>")
    assert first.startswith("sha256:") and first != second
    assert ids("<title>1</title>") == [first]  # the same in every capture


def test_versions_of_an_atom_entry_share_its_id() -> None:
    entry = "<entry><id>1</id><link href='/a'/><title>{}</title></entry>"
    assert [one.native_id for one in atom(entry.format("A") + entry.format("B")).entries] == [
        *("1", "1"),
    ]


def test_an_id_has_no_secret() -> None:
    [entry] = rss("<item><guid>https://example.org/a?token=abcdef123456</guid></item>").entries
    assert "abcdef123456" not in entry.native_id
