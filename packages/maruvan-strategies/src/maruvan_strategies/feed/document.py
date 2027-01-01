"""RSS and Atom documents as data (ADR-0058).

:func:`parse_feed` reads RSS 0.9x, 1.0 (RDF) and 2.0 and Atom 0.3 and 1.0 with the extensions
that feeds of sites and podcasts use. It knows nothing of HTTP or of captures, and reading the
same bytes again gives the same result: the strategy and its normalizer both rely on that.

Many feeds are not well-formed XML. What has one meaning is repaired: a bare ``&``, an entity
of HTML, a prefix that was not declared, a control character, a message of PHP before the
document. Of a document that is still broken, or was cut, the entries before the error count,
and :attr:`Document.problem` says what is wrong.

The ``<!DOCTYPE>`` is taken out before the document is parsed, so nothing in it is expanded or
asked for.
"""

from __future__ import annotations

import codecs
import datetime as dt
import email.utils
import hashlib
import html
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any
from urllib.parse import urljoin, urlsplit

from maruvan_core.checked import masked_id
from maruvan_core.encoding import encode_url, header_charset, normalize

from ..wordpress.content import SAFE_TAGS, plain

ATOM = ("http://www.w3.org/2005/atom", "http://purl.org/atom/ns#")
RSS_RDF = ("http://purl.org/rss/1.0", "http://my.netscape.com/rdf/simple/0.9")
PREFIXES = {
    **dict.fromkeys(ATOM, "atom"),
    "http://purl.org/rss/1.0/modules/content": "content",
    "http://purl.org/rss/1.0/modules/slash": "slash",
    "http://purl.org/rss/1.0/modules/syndication": "sy",
    "http://purl.org/dc/elements/1.1": "dc",
    "http://purl.org/dc/terms": "dcterms",
    "http://www.itunes.com/dtds/podcast-1.0.dtd": "itunes",
    "http://search.yahoo.com/mrss": "media",
    "http://www.rssboard.org/media-rss": "media",
    "http://wellformedweb.org/commentapi": "wfw",
    "http://rssnamespace.org/feedburner/ext/1.0": "feedburner",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#": "rdf",
    "http://www.w3.org/1999/xhtml": "xhtml",
    "http://www.w3.org/xml/1998/namespace": "xml",
}
"""Namespaces by their address in lower case and without a slash at the end: feeds write them
in several ways."""
_DECLARED = {prefix: address for address, prefix in reversed(PREFIXES.items()) if prefix != "xml"}
_OWN = re.compile(r"/rss[\d.]*/?$|/rss/1\.0/?$|/rdf/simple/0\.9/?$")
"""Addresses that some feeds give to the elements of RSS itself."""
_XMLNS = re.compile(r"\bxmlns:([\w.-]+)\s*=")
_PREFIX = re.compile(r"<([A-Za-z_][\w.-]*):[A-Za-z_]")
_ATTRIBUTE_PREFIX = re.compile(r"\s([A-Za-z_][\w.-]*):[A-Za-z_][\w.-]*\s*=\s*[\"']")
_CDATA = re.compile(r"(<!\[CDATA\[.*?\]\]>)", re.DOTALL)
_AMPERSAND = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)(\w+;)?")
_REFERENCE = re.compile(r"&#(?:(\d+)|x([0-9a-fA-F]+));")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")
_DECLARATION = re.compile(r"<\?xml[^>]*\?>")
_DOCTYPE = re.compile(r"<!DOCTYPE\b[^\[>]*(?:\[.*?\]\s*)?>", re.DOTALL | re.IGNORECASE)
_BEFORE_ROOT = re.compile(r"(?:\s+|<!--.*?-->|<\?.*?\?>)+", re.DOTALL)
_ROOT = re.compile(r"<(?:([\w.-]+):)?(rss|feed|RDF)\b([^>]*)>")
_ENCODING = re.compile(rb"""<\?xml[^>]*?\bencoding\s*=\s*["']([\w.:-]+)["']""")
JUNK = 4096
"""How far into an answer the document may begin: a script can print a warning before it."""
_MARKUP = re.compile(rf"&#?\w+;|</?(?:{'|'.join(sorted(SAFE_TAGS))})\b[^<]*>", re.IGNORECASE)
"""Signs that a text is HTML: RSS does not say which of the two it is."""
_ISO = re.compile(
    r"(\d{4})-(\d\d)-(\d\d)(?:[Tt ](\d\d):(\d\d)(?::(\d\d)(?:[.,]\d+)?)?\s*(Z|z|[+-]\d\d:?\d\d)?)?"
)
_MAILBOX = re.compile(r"(\S+@\S+)\s*\((.+)\)")
PLAYER = "application/x-shockwave-flash"
"""The type of what is a player of a video and not its file."""
SOUND_AND_FILM = ("audio/", "video/")


class NotAFeed(ValueError):
    """The document is something else."""


@dataclass(frozen=True)
class Markup:
    """A text as the feed has it."""

    source: str
    html: bool
    base: str
    """The address that its links are relative to."""


@dataclass(frozen=True)
class Person:
    id: str | None
    name: str | None


@dataclass(frozen=True)
class Medium:
    """A file that a feed or an entry names beside its text."""

    url: str
    type: str | None = None
    size: int | None = None
    title: str | None = None
    picture: bool = False
    """It stands for the feed or the entry, as the cover of an episode does."""

    @property
    def key(self) -> str:
        """Its ``native_id``: the address without secrets."""
        return masked_id(self.url)

    @property
    def plays(self) -> bool:
        return (self.type or "").startswith(SOUND_AND_FILM)


@dataclass
class Entry:
    number: int
    """Its place in the document, from 1."""
    guid: str | None = None
    url: str | None = None
    title: str | None = None
    content: Markup | None = None
    summary: Markup | None = None
    """Only when the entry has both."""
    author: Person | None = None
    created_at: str | None = None
    edited_at: str | None = None
    lang: str | None = None
    categories: tuple[str, ...] = ()
    media: tuple[Medium, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)
    native_id: str = ""


@dataclass
class Document:
    format: str
    """``rss 2.0``, ``rss 1.0``, ``atom 1.0``…"""
    title: str | None = None
    url: str | None = None
    """The site that the feed is of."""
    description: Markup | None = None
    lang: str | None = None
    author: Person | None = None
    image: Medium | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list)
    older: str | None = None
    """The page with the entries before these (RFC 5005)."""
    problem: str | None = None
    """Why the document ends before its end."""

    @property
    def podcast(self) -> bool:
        return any(medium.plays for entry in self.entries for medium in entry.media)


def looks_like_feed(data: bytes) -> bool:
    """Whether an answer is a feed, by its first element. The type that a server names says
    little: feeds come as ``text/xml``, ``text/html`` or anything else."""
    text = _start(_decoded(data[: 4 * JUNK], None))
    root = _ROOT.match(text)
    if root is None:
        return False
    name, attributes = root.group(2), root.group(3).lower()
    if name == "rss":
        return True
    return any(address in attributes for address in (ATOM if name == "feed" else RSS_RDF))


def parse_feed(data: bytes, content_type: str | None, url: str) -> Document:
    """The feed in the body of an answer from ``url``; :class:`NotAFeed` when it is none."""
    text = _start(_decoded(data, content_type))
    if _ROOT.match(text) is None:
        raise NotAFeed(_what(text))
    root, problem = _tree(text)
    name = _name(root.tag)
    if name == "atom:feed" or (name == "feed" and root.find("entry") is not None):
        document = _Atom(root, url).read()
    elif name in ("rss", "rdf:RDF"):
        document = _Rss(root, url).read()
    else:
        raise NotAFeed(f"its first element is <{root.tag}>")
    document.problem = problem
    _identify(document.entries, versions=document.format.startswith("atom"))
    return document


# --- from bytes to a tree -------------------------------------------------------------------


def _decoded(data: bytes, content_type: str | None) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    data = data.removeprefix(codecs.BOM_UTF8)
    declared = _ENCODING.search(data[:JUNK])
    label = declared.group(1).decode("ascii", "replace") if declared else None
    # a text in another encoding is hardly ever valid UTF-8 by chance, and both the header and
    # the declaration are often wrong
    named = [name for name in (header_charset(content_type), normalize(label)) if name]
    for name in ("utf-8", *named):
        try:
            return data.decode(name)
        except UnicodeDecodeError:
            continue
    return data.decode(named[0] if named else "utf-8", "replace")


def _start(text: str) -> str:
    """The document from its first element on, without what is before it."""
    declaration = text.find("<?xml", 0, JUNK)
    if declaration > 0:
        text = text[declaration:]
    text = _DECLARATION.sub("", text, count=1) if declaration >= 0 else text
    for _ in range(2):
        if before := _BEFORE_ROOT.match(text):
            text = text[before.end() :]
        if doctype := _DOCTYPE.match(text):
            text = text[doctype.end() :]
    return text


def _what(text: str) -> str:
    if re.match(r"<(!doctype\s+html|html)\b", text, re.IGNORECASE):
        return "it is an HTML page"
    if not text.strip():
        return "it is empty"
    element = re.match(r"<([\w:.-]+)", text)
    return f"its first element is <{element.group(1)}>" if element else "it is not XML"


def _tree(text: str) -> tuple[ET.Element, str | None]:
    """The tree of a document, and what is wrong with it when it is not whole."""
    try:
        return ET.fromstring(text), None
    except ET.ParseError:
        text = _repaired(text)
    try:
        return ET.fromstring(text), None
    except ET.ParseError as exc:
        return _beginning(text, exc), str(exc)


def _repaired(text: str) -> str:
    text = _REFERENCE.sub(_reference, _CONTROL.sub("", text))
    parts = _CDATA.split(text)
    parts[::2] = [_AMPERSAND.sub(_ampersand, part) for part in parts[::2]]
    marked = "".join(parts[::2])
    used = set(_PREFIX.findall(marked)) | set(_ATTRIBUTE_PREFIX.findall(marked))
    unknown = used - set(_XMLNS.findall(marked)) - {"xml", "xmlns"}
    text = "".join(parts)
    root = _ROOT.match(text)
    if not unknown or root is None:
        return text
    declared = "".join(
        f' xmlns:{prefix}="{_DECLARED.get(prefix, "urn:undeclared:" + prefix)}"'
        for prefix in sorted(unknown)
    )
    place = root.start(3)
    return f"{text[:place]}{declared}{text[place:]}"


def _reference(match: re.Match[str]) -> str:
    """A character that XML does not allow cannot be written as a number either."""
    decimal, hexadecimal = match.groups()
    code = int(decimal) if decimal else int(hexadecimal, 16)
    allowed = code in (9, 10, 13) or 32 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD
    return match.group(0) if allowed or 0x10000 <= code <= 0x10FFFF else ""


def _ampersand(match: re.Match[str]) -> str:
    named = match.group(1)
    if named and named in html.entities.html5:
        return html.escape(html.entities.html5[named], quote=False)
    return f"&amp;{named or ''}"


def _beginning(text: str, problem: ET.ParseError) -> ET.Element:
    """The tree up to the error, without the entry that the error is in."""
    parser: ET.XMLPullParser[Any] = ET.XMLPullParser(("start", "end"))
    unfinished: list[ET.Element] = []
    root: ET.Element | None = None
    try:
        parser.feed(text)
        parser.close()
    except ET.ParseError:
        pass  # a document that was cut: what came before the cut is there
    try:
        events: Iterator[Any] = parser.read_events()
        for event, element in events:
            if event == "start":
                root = element if root is None else root
                unfinished.append(element)
            else:
                unfinished.pop()
    except ET.ParseError:
        pass
    if root is None:
        raise NotAFeed(str(problem))
    for parent, child in pairwise(unfinished):
        if _name(child.tag).rpartition(":")[2] in ("item", "entry"):
            parent.remove(child)
            break
    return root


# --- elements -------------------------------------------------------------------------------


def _name(tag: Any) -> str:
    """``media:content`` for an element of a known namespace, else its name alone."""
    if not isinstance(tag, str):
        return ""  # a comment
    if not tag.startswith("{"):
        return tag
    address, _, name = tag[1:].partition("}")
    prefix = PREFIXES.get(address.lower().rstrip("/"))
    if prefix is not None:
        return f"{prefix}:{name}"
    return name if _OWN.search(address.lower()) else f"?:{name}"


class _Fields:
    """The children of an element by their names."""

    def __init__(self, element: ET.Element, base: str) -> None:
        self.element = element
        self.base = _base(element, base)
        self._by_name: dict[str, list[ET.Element]] = defaultdict(list)
        for child in element:
            self._by_name[_name(child.tag)].append(child)

    def all(self, *names: str) -> Iterator[ET.Element]:
        for name in names:
            yield from self._by_name.get(name, ())

    def text(self, *names: str) -> str | None:
        """The text of the first of these elements that has one."""
        return next((text for one in self.all(*names) if (text := _text(one))), None)

    def address(self, *names: str) -> str | None:
        return next((url for one in self.all(*names) if (url := _url(_text(one), self.base))), None)

    def extra(self, **names: str | tuple[str, ...]) -> dict[str, Any]:
        """Texts of elements under names of our own; what is not there is left out."""
        found = {
            key: self.text(*((name,) if isinstance(name, str) else name))
            for key, name in names.items()
        }
        return {key: value for key, value in found.items() if value is not None}


def _base(element: ET.Element, base: str) -> str:
    own = element.get("{http://www.w3.org/XML/1998/namespace}base")
    return (_url(own, base) or base) if own else base


def _lang(element: ET.Element) -> str | None:
    return element.get("{http://www.w3.org/XML/1998/namespace}lang") or None


def _text(element: ET.Element) -> str | None:
    return " ".join("".join(element.itertext()).split()) or None


def _source(element: ET.Element) -> str:
    """The text of an element with its line breaks."""
    return "".join(element.itertext()).strip()


def _url(value: str | None, base: str) -> str | None:
    """An address on the web, as it would be asked for."""
    if not value:
        return None
    try:
        url = encode_url(urljoin(base, value.strip()))
        return url if urlsplit(url).scheme in ("http", "https") and urlsplit(url).netloc else None
    except ValueError:
        return None


def _number(value: str | None) -> int | None:
    """A size. Feeds write 0 when they do not know it."""
    value = (value or "").strip()
    return int(value) or None if value.isascii() and value.isdigit() else None


def _type(value: str | None) -> str | None:
    return (value or "").split(";", 1)[0].strip().lower() or None


def _markup(source: str | None, base: str, *, is_html: bool | None = None) -> Markup | None:
    if not source or not source.strip():
        return None
    sure = is_html if is_html is not None else _MARKUP.search(source) is not None
    return Markup(source.strip(), sure, base)


def _title(source: str | None) -> str | None:
    """A title without the HTML that it may have."""
    if source is None:
        return None
    return " ".join((plain(source) if _MARKUP.search(source) else source).split()) or None


def read_date(value: str | None) -> str | None:
    """A date of RSS (RFC 822) or of Atom (RFC 3339) in UTC. One without a zone counts as UTC."""
    if not value:
        return None
    try:
        if iso := _ISO.fullmatch(value):
            year, month, day, hour, minute, second = (int(one or 0) for one in iso.groups()[:6])
            zone = (iso.group(7) or "Z").upper().replace(":", "")
            own = dt.UTC if zone == "Z" else dt.datetime.strptime(zone, "%z").tzinfo
            moment = dt.datetime(year, month, day, hour, minute, second, tzinfo=own)
        else:
            parts = email.utils.parsedate_tz(value)
            if parts is None:
                return None
            shift = dt.timedelta(seconds=parts[9] or 0)
            moment = dt.datetime(*parts[:6], tzinfo=dt.timezone(shift))
        return moment.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        return None


def _distinct(values: Sequence[str | None]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))


# --- what both formats have -----------------------------------------------------------------


def _older(links: Iterator[ET.Element], base: str) -> str | None:
    """RFC 5005: ``next`` in a feed of pages, ``prev-archive`` in one with archives."""
    found = {(link.get("rel") or "").strip().lower(): link.get("href") for link in links}
    return _url(found.get("next"), base) or _url(found.get("prev-archive"), base)


def _media(fields: _Fields, enclosures: list[Medium]) -> tuple[Medium, ...]:
    """The files of an entry, each address once."""
    groups = list(fields.all("media:group"))
    title = fields.text("media:title")
    found = enclosures
    contents = list(fields.all("media:content"))
    contents += [best for group in groups if (best := _best(group)) is not None]
    for content in contents:
        url = _url(content.get("url"), fields.base)
        kind = _type(content.get("type")) or _kind_of(content.get("medium"))
        if url is not None and kind != PLAYER:
            own = _Fields(content, fields.base).text("media:title") or title
            found.append(Medium(url, kind, _number(content.get("fileSize")), _title(own)))
    cover = next(
        (url for one in fields.all("itunes:image") if (url := _url(one.get("href"), fields.base))),
        None,
    )
    if cover is None and not any((one.type or "").startswith("image/") for one in found):
        thumbnails = [*fields.all("media:thumbnail")]
        for holder in (*groups, *contents):
            thumbnails += _Fields(holder, fields.base).all("media:thumbnail")
        cover = next((u for one in thumbnails if (u := _url(one.get("url"), fields.base))), None)
    if cover is not None:
        found.append(Medium(cover, picture=True))
    distinct: dict[str, Medium] = {}
    for medium in found:
        distinct.setdefault(medium.key, medium)
    return tuple(distinct.values())


def _kind_of(medium: str | None) -> str | None:
    """Media RSS may name only the kind of a file."""
    return f"{medium}/*" if medium in ("image", "audio", "video") else None


def _best(group: ET.Element) -> ET.Element | None:
    """Of the same thing in several forms the one the feed prefers, else the biggest."""

    def worth(content: ET.Element) -> tuple[bool, int, int]:
        width, size = _number(content.get("width")), _number(content.get("fileSize"))
        return content.get("isDefault") == "true", width or 0, size or 0

    forms = [one for one in group if _name(one.tag) == "media:content" and one.get("url")]
    forms = [one for one in forms if _type(one.get("type")) != PLAYER]
    return max(forms, key=worth, default=None)


def _described(fields: _Fields) -> str | None:
    """The description of Media RSS, for an entry that has no text of its own."""
    holders = [fields, *(_Fields(group, fields.base) for group in fields.all("media:group"))]
    return next(
        (_source(one) for holder in holders for one in holder.all("media:description")), None
    )


_EPISODE: dict[str, str | tuple[str, ...]] = {
    "duration": "itunes:duration",
    "season": "itunes:season",
    "episode": "itunes:episode",
    "episode_type": "itunes:episodeType",
    "explicit": "itunes:explicit",
    "keywords": "itunes:keywords",
    "subtitle": "itunes:subtitle",
    "rights": ("dc:rights", "atom:rights", "rights", "copyright"),
}


class _Rss:
    def __init__(self, root: ET.Element, url: str) -> None:
        self.root, self.url = root, url
        outer = _Fields(root, url)
        channel = next(outer.all("channel"), None)
        self.channel = _Fields(channel if channel is not None else root, outer.base)
        self.site = self.channel.address("link")
        # RSS 1.0 has the items beside the channel
        beside = outer.all("item") if channel is not None else ()
        self.items = [*self.channel.all("item"), *beside]

    def read(self) -> Document:
        channel = self.channel
        version = self.root.get("version") if _name(self.root.tag) == "rss" else "1.0"
        image = next(channel.all("image"), None)
        if image is None:  # RSS 1.0 has it beside the channel too
            image = next(_Fields(self.root, self.url).all("image"), None)
        covers = [_url(one.get("href"), channel.base) for one in channel.all("itunes:image")]
        if image is not None:
            covers.append(_Fields(image, channel.base).address("url"))
        cover = next((one for one in covers if one), None)
        texts = channel.all("description", "itunes:summary")
        summary = next((one for one in texts if _source(one)), None)
        topics = [one.get("text") for one in channel.element.iter() if _is_topic(one)]
        return Document(
            format=f"rss {version}" if version else "rss",
            title=_title(channel.text("title")),
            url=self.site,
            description=_markup(
                _source(summary) if summary is not None else None, self.site or channel.base
            ),
            lang=channel.text("language", "dc:language"),
            author=_person(channel.text("itunes:author", "dc:creator", "managingEditor")),
            image=Medium(cover, picture=True) if cover else None,
            extra=channel.extra(
                generator="generator",
                rights=("copyright", "dc:rights"),
                explicit="itunes:explicit",
                podcast_type="itunes:type",
                moved_to="itunes:new-feed-url",
                updated=("lastBuildDate", "pubDate", "dc:date"),
            )
            | _named("categories", [*(_text(one) for one in channel.all("category")), *topics]),
            entries=[self._entry(n, item) for n, item in enumerate(self.items, 1)],
            older=_older(channel.all("atom:link"), channel.base),
        )

    def _entry(self, number: int, item: ET.Element) -> Entry:
        fields = _Fields(item, self.channel.base)
        guid = next(fields.all("guid"), None)
        named = _text(guid) if guid is not None else None
        link = fields.address("link") or next(
            (
                url
                for one in fields.all("atom:link")
                if (one.get("rel") or "alternate") == "alternate"
                and (url := _url(one.get("href"), fields.base))
            ),
            None,
        )
        if link is None and guid is not None and guid.get("isPermaLink") != "false":
            link = _url(named, fields.base) if "://" in (named or "") else None
        about = item.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about")
        base = link or self.site or fields.base
        full = next(fields.all("content:encoded"), None)
        short = next((one for one in fields.all("description") if _source(one)), None)
        content = _markup(_source(full), base, is_html=True) if full is not None else None
        summary = _markup(_source(short), base) if short is not None else None
        if content is None:
            content, summary = summary, None
        if content is None:
            other = next(fields.all("itunes:summary"), None)
            source = _source(other) if other is not None else _described(fields)
            content = _markup(source, base)
        created = fields.text("pubDate", "dc:date", "dcterms:created", "atom:published")
        edited = fields.text("dcterms:modified", "atom:updated")
        enclosures = [
            Medium(url, _type(one.get("type")), _number(one.get("length")))
            for one in fields.all("enclosure")
            if (url := _url(one.get("url"), fields.base)) and _type(one.get("type")) != PLAYER
        ]
        return Entry(
            number=number,
            guid=named or about,
            url=fields.address("feedburner:origLink") or link,
            title=_title(fields.text("title", "itunes:title")),
            content=content,
            summary=summary,
            author=_person(fields.text("dc:creator", "author", "itunes:author")),
            created_at=read_date(created),
            edited_at=read_date(edited),
            lang=fields.text("dc:language"),
            categories=_distinct([_text(one) for one in fields.all("category", "dc:subject")]),
            media=_media(fields, enclosures),
            extra=fields.extra(
                **_EPISODE,
                comments_url="comments",
                comments_feed="wfw:commentRss",
                comments="slash:comments",
                source="source",
            )
            | ({"date": created} if created and read_date(created) is None else {}),
        )


class _Atom:
    def __init__(self, root: ET.Element, url: str) -> None:
        self.root = root
        self.feed = _Fields(root, url)
        self.author = self._author(self.feed)
        self.lang = _lang(root)

    def read(self) -> Document:
        feed = self.feed
        about = next((one for one in self._all(feed, "subtitle", "tagline") if _source(one)), None)
        old = "purl.org/atom" in self.root.tag
        logos = (_url(_text(one), feed.base) for one in self._all(feed, "logo", "icon"))
        logo = next((url for url in logos if url), None)
        entries = [self._entry(n, one) for n, one in enumerate(self._all(feed, "entry"), 1)]
        return Document(
            format=f"atom {self.root.get('version') or '0.3'}" if old else "atom 1.0",
            title=self._plain(next(self._all(feed, "title"), None)),
            url=self._link(feed, "alternate"),
            description=self._markup(about, feed.base) if about is not None else None,
            lang=self.lang,
            author=self.author,
            image=Medium(logo, picture=True) if logo else None,
            extra=feed.extra(
                generator=("atom:generator", "generator"),
                rights=("atom:rights", "rights"),
                updated=("atom:updated", "atom:modified", "updated"),
            ),
            entries=entries,
            older=_older(self._all(feed, "link"), feed.base),
        )

    @staticmethod
    def _all(fields: _Fields, *names: str) -> Iterator[ET.Element]:
        for name in names:
            yield from fields.all(f"atom:{name}", name)

    def _link(self, fields: _Fields, rel: str) -> str | None:
        links = [
            one
            for one in self._all(fields, "link")
            if (one.get("rel") or "alternate").strip().lower() == rel
        ]
        links.sort(key=lambda one: (_type(one.get("type")) or "text/html") != "text/html")
        return next((url for one in links if (url := _url(one.get("href"), fields.base))), None)

    def _author(self, fields: _Fields) -> Person | None:
        for one in self._all(fields, "author"):
            person = _Fields(one, fields.base)
            name = person.text("atom:name", "name")
            address = person.text("atom:email", "email", "atom:uri", "uri", "atom:url")
            if name or address:
                return Person(address, name or address)
        return None

    def _markup(self, element: ET.Element, base: str) -> Markup | None:
        """A text of Atom, which says what it is."""
        kind, base = (_type(element.get("type")) or "text"), _base(element, base)
        if kind in ("xhtml", "application/xhtml+xml"):
            return _markup(_xhtml(element), base, is_html=True)
        if kind in ("html", "text/html"):
            return _markup(_source(element), base, is_html=True)
        if kind in ("text", "text/plain"):
            # Atom 0.3 has HTML here, and some feeds of 1.0 do
            return _markup(_source(element), base)
        return None  # a picture or a document in the feed itself

    def _plain(self, element: ET.Element | None) -> str | None:
        found = self._markup(element, self.feed.base) if element is not None else None
        if found is None:
            return None
        return " ".join((plain(found.source) if found.html else found.source).split()) or None

    def _entry(self, number: int, element: ET.Element) -> Entry:
        fields = _Fields(element, self.feed.base)
        link = self._link(fields, "alternate")
        full = next(self._all(fields, "content"), None)
        short = next(self._all(fields, "summary"), None)
        content = self._markup(full, fields.base) if full is not None else None
        summary = self._markup(short, fields.base) if short is not None else None
        if content is None:
            content, summary = summary, None
        if content is None:
            content = _markup(_described(fields), fields.base)
        published = fields.text("atom:published", "atom:issued", "published", "dc:date")
        updated = fields.text("atom:updated", "atom:modified", "updated")
        source = next(self._all(fields, "source"), None)
        author = self._author(fields)
        if author is None and source is not None:
            author = self._author(_Fields(source, fields.base))
        enclosures = [
            Medium(url, _type(one.get("type")), _number(one.get("length")), one.get("title"))
            for one in self._all(fields, "link")
            if (one.get("rel") or "").strip().lower() == "enclosure"
            and (url := _url(one.get("href"), fields.base))
            and _type(one.get("type")) != PLAYER
        ]
        out_of_line = _url(full.get("src"), fields.base) if full is not None else None
        created = read_date(published) or read_date(updated)
        edited = read_date(updated)
        return Entry(
            number=number,
            guid=fields.text("atom:id", "id"),
            url=fields.address("feedburner:origLink") or link,
            title=self._plain(next(self._all(fields, "title"), None)),
            content=content,
            summary=summary,
            author=author or self.author,
            created_at=created,
            edited_at=edited if edited != created else None,
            lang=_lang(element),
            categories=_distinct(
                [
                    " ".join((one.get("label") or one.get("term") or "").split())
                    for one in self._all(fields, "category")
                ]
            ),
            media=_media(fields, enclosures),
            extra=fields.extra(**_EPISODE) | ({"content_url": out_of_line} if out_of_line else {}),
        )


def _is_topic(element: ET.Element) -> bool:
    return _name(element.tag) == "itunes:category" and bool(element.get("text"))


def _named(key: str, values: Sequence[str | None]) -> dict[str, Any]:
    found = _distinct(values)
    return {key: list(found)} if found else {}


def _person(value: str | None) -> Person | None:
    """``editor@example.org (Ann Lee)``, or only one of the two."""
    if value is None:
        return None
    mailbox = _MAILBOX.fullmatch(value)
    if mailbox is not None:
        return Person(mailbox.group(1), mailbox.group(2).strip())
    return Person(None, _title(value))


def _xhtml(element: ET.Element) -> str:
    """The children of an element as HTML: XHTML has its elements in a namespace."""
    parts = [html.escape(element.text or "", quote=False)]
    for child in element:
        for one in child.iter():
            if isinstance(one.tag, str):
                one.tag = one.tag.rpartition("}")[2]
        parts.append(ET.tostring(child, encoding="unicode", method="html"))
    return "".join(parts)


def _identify(entries: list[Entry], *, versions: bool) -> None:
    """Give every entry its ``native_id``: the one the feed gives it, else its address, else
    what is known of it. An id or an address that several entries of the document share names
    none of them: some programs write the address of the site everywhere. Atom may have
    several ``versions`` of an entry: they share the id and the address."""
    by_guid: dict[str, set[Any]] = defaultdict(set)
    by_url: dict[str, set[Any]] = defaultdict(set)
    for entry in entries:
        about = None if versions and entry.url else (entry.title, entry.created_at)
        if entry.guid:
            by_guid[entry.guid].add((entry.url, about))
        if entry.url:
            by_url[entry.url].add((entry.guid, about))
    for entry in entries:
        if entry.guid and len(by_guid[entry.guid]) == 1:
            entry.native_id = masked_id(entry.guid)
        elif entry.url and len(by_url[entry.url]) == 1:
            entry.native_id = masked_id(entry.url)
        else:
            known = [entry.guid, entry.url, entry.title, entry.created_at]
            entry.native_id = (
                f"sha256:{hashlib.sha256(json.dumps(known).encode()).hexdigest()[:32]}"
            )


__all__ = [
    "Document",
    "Entry",
    "Markup",
    "Medium",
    "NotAFeed",
    "Person",
    "looks_like_feed",
    "parse_feed",
    "read_date",
]
