"""What a search looks for: the words, the syntax of a query, and where its words are in a text
(FR-SRCH-03, FR-SRCH-05, FR-SRCH-07, ADR-0030, ADR-0045).

A query is words, ``"a phrase"``, ``-word``, ``a OR b``, ``word*`` and the fields ``author:``,
``site:`` and ``type:``. It becomes one FTS5 expression, fields included: :func:`tags_of` puts
the kind, the type and the site of an entity into the index as words of a column of their own,
so any of them may be excluded or stand next to ``OR``.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cache, lru_cache
from typing import Any
from urllib.parse import urlsplit

import snowballstemmer

from maruvan_schemas import load as load_schema

from .errors import UsageError
from .file_types import TYPES, mime_of, type_of
from .hosts import ascii_host

MAX_QUERY_CHARS = 1000
MAX_TERMS = 32
SNIPPET_CHARS = 240
MAX_INDEXED_CHARS = 1_000_000
"""Longest title or text of one entity that goes into the index."""
HIGHLIGHT = "**"
SEEN_WORDS = 100_000
"""Words a snippet matcher remembers before it starts again."""
FILES = frozenset({"file", "folder", "media"})
"""Kinds of entities that have a type of a file."""
TOKEN = re.compile(r"[^\W_]+")
MIME = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/(?:[a-z0-9][a-z0-9!#$&^_.+-]{0,126}|\*)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SPACE = re.compile(r"\s+")
_QUERY = re.compile(
    r'(?P<sign>-?)(?P<field>(?:author|site|type):)\s*(?:"(?P<exact>[^"]*)"?|(?P<value>[^\s"]\S*))?'
    r'|(?P<minus>-?)"(?P<phrase>[^"]*)"?|(?P<word>\S+)',
    re.IGNORECASE,
)
_CYRILLIC = re.compile("[а-я]")
_LATIN = re.compile("[a-z]")
_STEMMERS = {"ru": snowballstemmer.stemmer("russian"), "en": snowballstemmer.stemmer("english")}
_STEM_LOCK = threading.Lock()  # a Snowball stemmer keeps its state between calls


# --- words ------------------------------------------------------------------------------


def normalize(text: str) -> str:
    """NFKC, case folded, ё as е (FR-SRCH-03)."""
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def tokens(text: str) -> list[str]:
    return TOKEN.findall(normalize(text))


@lru_cache(maxsize=200_000)
def stem(token: str) -> str:
    """The Snowball stem of a normalized word: Russian for Cyrillic, English for Latin."""
    if _CYRILLIC.search(token):
        language = "ru"
    elif _LATIN.search(token):
        language = "en"
    else:
        return token
    with _STEM_LOCK:
        return str(_STEMMERS[language].stemWord(token))


def terms(text: str) -> str:
    """What the index matches words against: each stem, and the word if it differs."""
    out: list[str] = []
    for token in tokens(text):
        root = stem(token)
        out.append(root)
        if root != token:
            out.append(token)
    return " ".join(out)


def clean(text: str) -> str:
    """Text of the archive for a terminal or an agent: no control characters, no bidi
    overrides, runs of white space as one space."""
    return _SPACE.sub(" ", _CONTROL.sub(" ", text)).strip()


# --- fields -----------------------------------------------------------------------------


@cache
def entity_kinds() -> tuple[str, ...]:
    return tuple(load_schema("entity")["properties"]["kind"]["enum"])


def tag(name: str, value: str) -> str:
    """A fact of an entity as one word of the index, which no word of a text is like: FTS5
    would split a host name or a MIME type at its dots."""
    return f"{name}x{value.encode('utf-8', 'replace').hex()}"


def host_of(url: Any) -> str | None:
    """The site of an address, as ``site:`` compares it."""
    if not isinstance(url, str):
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return ascii_host(host) if host else None


def file_type_of(entity: dict[str, Any]) -> str | None:
    """What a file is for people (FR-SRCH-04); None for an entity that is no file."""
    return type_of(entity) if entity.get("kind") in FILES else None


def tags_of(entity: dict[str, Any]) -> list[str]:
    """What ``type:`` and ``site:`` find an entity by. A site is found by the name of each
    domain that it is in: ``www.example.org`` by ``example.org`` too."""
    tags = [tag("kind", str(entity.get("kind")))]
    type_ = file_type_of(entity)
    if type_ is not None:
        tags.append(tag("type", type_))
        mime = (mime_of(entity) or "").partition(";")[0].strip().lower()
        if MIME.fullmatch(mime):
            tags += [tag("mime", mime), tag("mime", f"{mime.partition('/')[0]}/*")]
    host = host_of(entity.get("url"))
    if host:
        labels = host.split(".")
        whole = ":" in host or labels[-1].isdecimal()  # an IP address is in no domain
        starts = range(1 if whole else len(labels))
        tags += [tag("site", ".".join(labels[start:])) for start in starts]
    return tags


def _author(value: str, prefix: bool) -> str:
    parts = tokens(value)
    if not parts:
        raise UsageError('author: takes a name, such as author:Smith or author:"Ann Smith"')
    return f'author : "{" ".join(parts)}"' + (" *" if prefix else "")


def _site(value: str) -> str:
    """The clause of ``site:``: a host with everything below it. The address of a page is
    refused, because the search would find the whole site instead."""
    address = value if "://" in value else f"//{value}"
    host = host_of(address)
    parts = urlsplit(address if host else "")
    if not host or _SPACE.search(host) or parts.path not in ("", "/") or parts.query:
        raise UsageError(f"site: takes the name of a site, such as site:example.org, not {value!r}")
    return f'tags : "{tag("site", host.removeprefix("*."))}"'


def _type(value: str) -> str:
    """The clause of ``type:``: a kind of entities, a type of files or a MIME type. ``video`` is
    both a kind and a type, and finds both."""
    wanted = value.strip().lower()
    names = [("kind", wanted)] if wanted in entity_kinds() else []
    if wanted in TYPES:
        names.append(("type", wanted))
    if not names and MIME.fullmatch(wanted):
        names.append(("mime", wanted))
    if not names:
        known = ", ".join(dict.fromkeys((*entity_kinds(), *TYPES)))
        raise UsageError(
            f"unknown type {value!r}: use {known}, or a MIME type such as application/pdf "
            "or image/*"
        )
    return "tags : (" + " OR ".join(f'"{tag(*name)}"' for name in names) + ")"


def _field(name: str, value: str, quoted: bool) -> str:
    """The clause of ``author:``, ``site:`` or ``type:``."""
    if name == "author":
        return _author(value, prefix=not quoted and value.endswith("*"))
    if not value.strip():
        example = "site:example.org" if name == "site" else "type:pdf"
        raise UsageError(f"{name}: takes a value, such as {example}")
    return _site(value.strip()) if name == "site" else _type(value)


# --- queries ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Wanted:
    """One word of a query with its stem, or one phrase as :func:`tokens` gives its words."""

    forms: tuple[str, ...]
    prefix: bool = False
    phrase: bool = False


@dataclass(frozen=True)
class Query:
    """A parsed query: the FTS5 expression and the words to highlight in snippets."""

    text: str
    match: str
    words: frozenset[str] = frozenset()
    prefixes: tuple[str, ...] = ()
    wanted: tuple[Wanted, ...] = ()
    """The same words and phrases one by one, for :func:`best_part`."""

    @property
    def ranked(self) -> bool:
        """Whether some results are better than others: fields alone say only yes or no."""
        return bool(self.words or self.prefixes)


def parse_query(text: str) -> Query:
    """Words (all of them), "a phrase" (exactly), -word (not), a OR b, word* (prefix), and the
    fields ``author:NAME``, ``site:example.org`` (with its subdomains) and ``type:pdf``."""
    if len(text) > MAX_QUERY_CHARS:
        raise UsageError(f"the query is longer than {MAX_QUERY_CHARS} characters")
    groups: list[list[str]] = []
    negative: list[str] = []
    words: set[str] = set()
    prefixes: list[str] = []
    wanted: list[Wanted] = []
    join = False
    count = 0
    for found in _QUERY.finditer(text):
        sign = found["sign"] or found["minus"]
        highlight: set[str] = set()
        starts: list[str] = []
        if found["field"] is not None:
            quoted = found["exact"] is not None
            value = found["exact"] if quoted else found["value"] or ""
            clause = _field(found["field"][:-1].lower(), value, quoted)
        elif found["word"] == "OR":
            join = bool(groups)
            continue
        else:
            word, phrase = found["word"], found["phrase"]
            if phrase is None and word.startswith("-") and len(word) > 1:
                sign, word = "-", word[1:]
            parts = tokens(word if phrase is None else phrase)
            if not parts:
                continue
            prefix = phrase is None and word.endswith("*")
            exact = phrase is not None or len(parts) > 1
            forms = [" ".join(parts)] if exact else sorted({parts[0], stem(parts[0])})
            if exact:
                # a phrase, or a word with punctuation inside ("e-mail"): the exact words in order
                clause = f'exact : "{forms[0]}"' + (" *" if prefix else "")
                highlight = set(parts)
                starts = [parts[-1]] if prefix else []
            else:
                star = " *" if prefix else ""
                clause = "{title body} : (" + " OR ".join(f'"{f}"{star}' for f in forms) + ")"
                highlight = set() if prefix else set(forms)
                starts = forms if prefix else []
            if not sign:
                wanted.append(Wanted(tuple(forms), prefix, exact))
        count += 1
        if count > MAX_TERMS:
            raise UsageError(f"the query has more than {MAX_TERMS} words and phrases")
        clause = f"({clause})"
        if sign:
            negative.append(clause)
            join = False
            continue
        words.update(highlight)
        prefixes.extend(starts)
        if join and groups:
            groups[-1].append(clause)
        else:
            groups.append([clause])
        join = False
    if not groups:
        raise UsageError(
            "give words to search for; a query of excluded words only (-word) finds nothing"
        )
    match = " AND ".join(g[0] if len(g) == 1 else "(" + " OR ".join(g) + ")" for g in groups)
    for clause in negative:
        match = f"({match}) NOT {clause}"
    return Query(text, match, frozenset(words), tuple(prefixes), tuple(wanted))


# --- the words of a query in a text -------------------------------------------------------


def excerpt(text: str | None, query: Query, limit: int = SNIPPET_CHARS) -> list[tuple[str, bool]]:
    """A piece of ``text`` around its first match (FR-SRCH-05), cut at the words that match:
    each part and whether it does."""
    if not text:
        return []
    # composed letters, as the index has them: a combining mark is not a word character
    text = unicodedata.normalize("NFC", clean(text[:MAX_INDEXED_CHARS]))
    candidates, matches = _matcher(query)
    first = next((m for m in candidates.finditer(text) if matches(m.group())), None)
    if first is None:
        shown = text if len(text) <= limit else text[:limit].rstrip() + "…"
        return [(shown, False)] if shown else []
    start = max(0, first.start() - limit // 3)
    if start:
        space = text.find(" ", start, first.start())
        start = space + 1 if space >= 0 else start
    end = min(len(text), start + limit)
    if end < len(text):
        space = text.rfind(" ", first.end(), end)
        end = space if space > 0 else end
    parts: list[tuple[str, bool]] = [("…", False)] if start else []
    position = start
    for found in candidates.finditer(text, start, end):
        if matches(found.group()):
            parts += [(text[position : found.start()], False), (found.group(), True)]
            position = found.end()
    parts += [(text[position:end], False), ("…" if end < len(text) else "", False)]
    return [part for part in parts if part[0]]


def snippet(text: str | None, query: Query, limit: int = SNIPPET_CHARS) -> str:
    """:func:`excerpt` as one text, matches marked with ``**``."""
    return "".join(
        f"{HIGHLIGHT}{part}{HIGHLIGHT}" if found else part
        for part, found in excerpt(text, query, limit)
    )


def places(text: str, query: Query) -> Iterator[tuple[int, int]]:
    """Where the words of a query are in a text, for a viewer that marks them."""
    candidates, matches = _matcher(query)
    for found in candidates.finditer(text):
        if matches(found.group()):
            yield found.span()


def best_part(parts: list[str], query: Query) -> int | None:
    """Which part of a long text has the most of what a query looks for, the first of equals.
    ``None``: no part has any of it."""
    candidates, matches = _matcher(query)
    phrases = any(one.phrase for one in query.wanted)
    best, most = None, -1
    for number, part in enumerate(parts):
        words = {normalize(m.group()) for m in candidates.finditer(part) if matches(m.group())}
        if not words:
            continue
        words |= {stem(word) for word in words}
        text = f" {' '.join(tokens(part))} " if phrases else ""
        score = sum(_is_there(one, words, text) for one in query.wanted)
        if score > most:
            best, most = number, score
        if score == len(query.wanted):
            break
    return best


def _is_there(one: Wanted, words: set[str], text: str) -> bool:
    if one.phrase:
        return f" {one.forms[0]}{'' if one.prefix else ' '}" in text
    if one.prefix:
        return any(word.startswith(one.forms) for word in words)
    return not words.isdisjoint(one.forms)


@lru_cache(maxsize=8)
def _matcher(query: Query) -> tuple[re.Pattern[str], Callable[[str], bool]]:
    """The words of a text that may match, and whether one does, remembered for the words
    seen with this query (the snippets of one page share it).

    Snowball changes only the ends of words, so a word can match only when it begins like a
    query word or prefix: the pattern finds those words without Python looking at the others.
    """
    words, prefixes = query.words, query.prefixes
    starts = {word[:3] for word in words} | {prefix[:3] for prefix in prefixes}
    alternatives = sorted({re.escape(start).replace("е", "[её]") for start in starts if start})
    candidates = re.compile(
        r"(?<![^\W_])(?:" + "|".join(alternatives or ["(?!)"]) + r")[^\W_]*", re.IGNORECASE
    )
    seen: dict[str, bool] = {}

    def decide(raw: str) -> bool:
        token = normalize(raw)
        if token in words or token.startswith(prefixes):
            return True
        if token[:3] not in starts:
            return False
        root = stem(token)
        return root in words or root.startswith(prefixes)

    def matches(raw: str) -> bool:
        answer = seen.get(raw)
        if answer is None:
            if len(seen) >= SEEN_WORDS:
                seen.clear()
            answer = seen[raw] = decide(raw)
        return answer

    return candidates, matches


# --- days ---------------------------------------------------------------------------------


def day_of(value: str) -> date:
    """A day that the user names."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise UsageError(f"{value!r} is not a day such as 2026-03-01")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise UsageError(f"there is no day {value}") from None


def midnight(day: date) -> int:
    """When a day begins on the clock of this computer. The first and the last days of the
    calendar are out of its reach: they are before or after everything."""
    try:
        return int(datetime(day.year, day.month, day.day).astimezone().timestamp())
    except (OverflowError, OSError, ValueError):
        return 2**62 if day.year > 1970 else -(2**62)


def end_of(day: date) -> int:
    """When the next day begins on the clock of this computer."""
    return midnight(day + timedelta(days=min(1, (date.max - day).days)))


__all__ = [
    "Query",
    "best_part",
    "clean",
    "day_of",
    "end_of",
    "entity_kinds",
    "excerpt",
    "file_type_of",
    "midnight",
    "parse_query",
    "places",
    "snippet",
    "tag",
    "tags_of",
    "terms",
    "tokens",
]
