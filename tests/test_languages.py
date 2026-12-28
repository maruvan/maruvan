"""The languages of the interface outside its pages (ADR-0048, FR-UI-06): the language of a
locale and the catalogs of the core, which must have every text that the built-in strategies,
the drafts and the plain view give in English."""

from __future__ import annotations

import ast
import importlib
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from maruvan_cli.serve.server import NO_PAGES_TEXT
from maruvan_core import drafts, languages, templates
from maruvan_core.languages import LANGUAGES, catalog, language_of, locale_language, translated
from maruvan_core.view_texts import RU
from maruvan_core.viewer.texts import TEXTS

STRATEGIES = Path(__file__).resolve().parent.parent / "packages/maruvan-strategies/src"
CATALOGS = [language for language in LANGUAGES if language not in ("en", "ru")]
FIELD = re.compile(r"\{\w+\}")


def _texts(node: ast.expr, names: dict[str, Any]) -> Iterator[str]:
    """The texts of a literal; a value inside an f-string is a field, whatever its name."""
    if isinstance(node, ast.List | ast.Tuple):
        for item in node.elts:
            yield from _texts(item, names)
    elif isinstance(node, ast.JoinedStr):
        yield "".join(
            str(part.value) if isinstance(part, ast.Constant) else "{}" for part in node.values
        )
    elif isinstance(node, ast.Name):
        yield names[node.id]
    else:
        yield ast.literal_eval(node)


def strategy_texts() -> set[str]:
    """The English side of every ``{"ru": …, "en": …}`` in the built-in strategies."""
    found: set[str] = set()
    for path in sorted(STRATEGIES.rglob("*.py")):
        module = ".".join(path.relative_to(STRATEGIES).with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Dict):
                continue
            sides = {
                key.value: value
                for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant)
            }
            if {"ru", "en"} <= set(sides):
                found.update(_texts(sides["en"], vars(importlib.import_module(module))))
    return found


@pytest.mark.parametrize("language", CATALOGS)
def test_nfr_i18n_01_a_catalog_has_every_text(language: str) -> None:
    """A new text of a strategy needs its translations, and one that is gone takes them along."""
    wanted = strategy_texts() | set(RU) | {en for en, _ in drafts._LABELS.values()}
    wanted.add(drafts.DRAFT_NOTE["en"])
    for name, text in templates._builtin():
        about = templates.read_template(name, text).data
        assert set(about["title"]) == set(about["description"]) == {"en", "ru"}
        wanted |= {about["title"]["en"], about["description"]["en"]}
    assert len(wanted) > 200
    found = catalog(language)
    assert {FIELD.sub("{}", text) for text in found} == wanted
    assert all(text.strip() for text in found.values())


@pytest.mark.parametrize("language", CATALOGS)
def test_nfr_i18n_02_a_translation_keeps_the_fields_and_the_names(language: str) -> None:
    """The fields, the requirements, the addresses and the options are the same in all of them."""
    exact = re.compile(r"\{\w+\}|(?:FR|ADR)-[\w-]+|https?://\S+|\b[a-z]+\.[a-z]+\.[a-z]+\b|`[^`]+`")
    for text, translation in catalog(language).items():
        assert sorted(exact.findall(text)) == sorted(exact.findall(translation)), translation


def test_nfr_i18n_01_a_text_with_a_field_is_translated_with_its_value() -> None:
    text = "the wiki has about 25,000 pages, more than the default limit max_pages=10000"
    german = "das Wiki hat etwa 25,000 Seiten, mehr als die Standardgrenze max_pages=10000"
    assert translated(text, "de") == german
    assert translated("a text of a plugin", "de") is None
    assert translated("Posts", "../de") is None


def test_nfr_i18n_01_the_pages_of_the_servers_speak_every_language() -> None:
    assert set(TEXTS) == set(NO_PAGES_TEXT) == set(LANGUAGES)
    fields = {key: sorted(FIELD.findall(text)) for key, text in TEXTS["en"].items()}
    for texts in TEXTS.values():
        assert {key: sorted(FIELD.findall(text)) for key, text in texts.items()} == fields


@pytest.mark.parametrize(
    ("locale", "language"),
    [
        ("hy_AM.UTF-8", "hy"),
        ("fr_FR@euro", "fr"),
        ("de", "de"),
        ("ru-RU", "ru"),
        ("en_GB.UTF-8", "en"),
        ("C.UTF-8", "en"),
        ("ja_JP.UTF-8", "en"),
        ("", "en"),
    ],
)
def test_fr_ui_06_the_language_of_a_locale(
    monkeypatch: pytest.MonkeyPatch, locale: str, language: str
) -> None:
    assert language_of(locale) == language
    for name in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", locale)
    assert locale_language() == languages.locale_language() == language
