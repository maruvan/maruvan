"""Texts of the page around a capture, in the languages of the interface."""

from __future__ import annotations

from ..languages import Language

_LINK = '<a href="{0}" target="_blank" rel="noreferrer noopener">{1}</a>'

TEXTS: dict[Language, dict[str, str]] = {
    "en": {
        "partial": "partial capture",
        "original": "original",
        "pages": "Pages",
        "search": "Search by URL and title",
        "none": "No pages found",
        "error": "Maruvan does not answer. Is it still running?",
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
        "error": "Maruvan не отвечает. Программа ещё работает?",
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
    "hy": {
        "partial": "մասնակի պատճեն",
        "original": "բնօրինակ",
        "pages": "Էջեր",
        "search": "Որոնում ըստ հասցեի և վերնագրի",
        "none": "Էջեր չեն գտնվել",
        "error": "Maruvan-ը չի պատասխանում։ Արդյո՞ք այն դեռ աշխատում է։",
        "more": "Ցույց տալ ավելին",
        "content": "Պահված բովանդակություն",
        "static": "Պահված բովանդակություն՝ ցույց տրված առանց սկրիպտների և առանց ցանցի։",
        "replay": (
            "Ցույց է տրված առանց ցանցի՝ "
            + _LINK.format("{source}", "ReplayWeb.page {version}")
            + " և "
            + _LINK.format("{worker}", "wabac.js")
            + ' ծրագրերով, AGPL-3.0-or-later (<a href="license.txt" target="_blank">լիցենզիա</a>)։'
        ),
    },
    "fr": {
        "partial": "capture partielle",
        "original": "original",
        "pages": "Pages",
        "search": "Rechercher par adresse et titre",
        "none": "Aucune page trouvée",
        "error": "Maruvan ne répond pas. Fonctionne-t-il encore\u00a0?",
        "more": "Afficher plus",
        "content": "Contenu enregistré",
        "static": "Contenu enregistré, affiché sans scripts et sans réseau.",
        "replay": (
            "Affiché sans réseau par "
            + _LINK.format("{source}", "ReplayWeb.page {version}")
            + " avec "
            + _LINK.format("{worker}", "wabac.js")
            + ', AGPL-3.0-or-later (<a href="license.txt" target="_blank">licence</a>).'
        ),
    },
    "de": {
        "partial": "unvollständiger Snapshot",
        "original": "Original",
        "pages": "Seiten",
        "search": "Nach Adresse und Titel suchen",
        "none": "Keine Seiten gefunden",
        "error": "Maruvan antwortet nicht. Läuft es noch?",
        "more": "Mehr anzeigen",
        "content": "Gespeicherter Inhalt",
        "static": "Gespeicherter Inhalt, ohne Skripte und ohne Netz angezeigt.",
        "replay": (
            "Ohne Netz angezeigt mit "
            + _LINK.format("{source}", "ReplayWeb.page {version}")
            + " und "
            + _LINK.format("{worker}", "wabac.js")
            + ', AGPL-3.0-or-later (<a href="license.txt" target="_blank">Lizenz</a>).'
        ),
    },
}
