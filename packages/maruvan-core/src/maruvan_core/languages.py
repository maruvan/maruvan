"""The languages of the interface (FR-UI-06, NFR-I18N-01, ADR-0048).

A text of the core or of a strategy is written in English and Russian where it is used. The
other languages are catalogs, ``locales/<language>.json``, whose keys are the English texts: a
strategy does not have to know them, and ``describe`` does not grow with every language. A key
with ``{name}`` stands for a text with a number or a command in that place. The texts of the
pages are in ``ui/src/locales/``.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from importlib.resources import files
from typing import Literal, get_args

Language = Literal["en", "ru", "hy", "fr", "de"]
LANGUAGES: tuple[Language, ...] = get_args(Language)
_FIELD = re.compile(r"\\\{(\w+)\\\}")


def language_of(locale: str) -> Language:
    """The language for a locale such as ``fr_CA.UTF-8``; English when there is none."""
    code = re.split(r"[-_.@]", locale.strip().lower())[0]
    return next((language for language in LANGUAGES if language == code), "en")


def locale_language() -> Language:
    """The language of the user by the locale: for drafts, the choice card and the viewer."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if value:
            return language_of(value)
    return "en"


@lru_cache
def catalog(language: str) -> dict[str, str]:
    """Translations by the English text; empty for a language without a catalog."""
    if language not in LANGUAGES:
        return {}
    source = files(__package__).joinpath("locales", f"{language}.json")
    if not source.is_file():
        return {}
    found: dict[str, str] = json.loads(source.read_text(encoding="utf-8"))
    return found


@lru_cache
def _patterns(language: str) -> list[tuple[re.Pattern[str], str]]:
    return [
        (re.compile(_FIELD.sub(r"(?P<\1>.+?)", re.escape(text)), re.DOTALL), translation)
        for text, translation in catalog(language).items()
        if "{" in text
    ]


def translated(text: str, language: str) -> str | None:
    """An English text in another language, or None when the catalog does not have it."""
    found = catalog(language).get(text)
    if found is not None:
        return found
    for pattern, translation in _patterns(language):
        match = pattern.fullmatch(text)
        if match:
            return translation.format(**match.groupdict())
    return None
