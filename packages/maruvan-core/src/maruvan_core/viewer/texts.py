"""Texts of the page around a capture, in the languages of the interface."""

from __future__ import annotations

from typing import Literal

_LINK = '<a href="{0}" target="_blank" rel="noreferrer noopener">{1}</a>'

TEXTS: dict[Literal["ru", "en"], dict[str, str]] = {
    "en": {
        "partial": "partial capture",
        "original": "original",
        "pages": "Pages",
        "search": "Search by URL and title",
        "none": "No pages found",
        "error": "Maruvan does not answer. Is maruvan view still running?",
        "more": "Show more",
        "content": "Saved content",
        "static": "Saved content, shown without scripts and without a network.",
        "replay": (
            "Shown without a network by "
            + _LINK.format("{source}", "ReplayWeb.page {version}")
            + " with "
            + _LINK.format("{worker}", "wabac.js")
            + ', AGPL-3.0-or-later (<a href="license.txt" target="_blank">license</a>).'
        ),
    },
    "ru": {
        "partial": "неполный снимок",
        "original": "оригинал",
        "pages": "Страницы",
        "search": "Поиск по URL и заголовку",
        "none": "Страниц не найдено",
        "error": "Maruvan не отвечает. Команда maruvan view ещё работает?",
        "more": "Показать ещё",
        "content": "Сохранённое содержимое",
        "static": "Сохранённое содержимое, показано без скриптов и без сети.",
        "replay": (
            "Показано без сети с помощью "
            + _LINK.format("{source}", "ReplayWeb.page {version}")
            + " и "
            + _LINK.format("{worker}", "wabac.js")
            + ', AGPL-3.0-or-later (<a href="license.txt" target="_blank">лицензия</a>).'
        ),
    },
}
