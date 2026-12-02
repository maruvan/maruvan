"""Choosing a strategy from detection and drafting ``project.yaml`` (FR-PRJ-06, FR-CLI-02)."""

from __future__ import annotations

import datetime as dt
import io
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import LiteralScalarString

from .errors import UsageError

Policy = Literal["recommended"] | None

_TRANSLIT = dict(
    zip(
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
        [
            "a",
            "b",
            "v",
            "g",
            "d",
            "e",
            "e",
            "zh",
            "z",
            "i",
            "y",
            "k",
            "l",
            "m",
            "n",
            "o",
            "p",
            "r",
            "s",
            "t",
            "u",
            "f",
            "kh",
            "ts",
            "ch",
            "sh",
            "shch",
            "-",
            "y",
            "-",
            "e",
            "yu",
            "ya",
        ],
        strict=True,
    )
)
_TRANSLIT.update({"ъ": "", "ь": ""})
_LABELS: dict[str, tuple[str, str]] = {
    "file": ("File by URL", "Файл по ссылке"),
    "website": ("Website", "Веб-сайт"),
    "web.page": ("Web page", "Веб-страница"),
    "website.wordpress": ("WordPress site", "Сайт на WordPress"),
    "website.mediawiki": ("MediaWiki wiki", "Вики на MediaWiki"),
    "website.dokuwiki": ("DokuWiki wiki", "Вики на DokuWiki"),
    "website.confluence": ("Confluence space", "Пространства Confluence"),
    "website.xwiki": ("XWiki wiki", "Вики на XWiki"),
    "website.wikijs": ("Wiki.js wiki", "Вики на Wiki.js"),
    "telegram.channel": ("Telegram channel", "Telegram-канал"),
    "telegram.post": ("Telegram post", "Пост в Telegram"),
    "telegram.account": ("Telegram account", "Аккаунт Telegram"),
    "cloud.yandex_disk": ("Yandex.Disk public resource", "Публичный ресурс Яндекс.Диска"),
    "cloud.gdrive": ("Google Drive resource", "Ресурс Google Drive"),
}


@dataclass(frozen=True)
class Choice:
    candidate: dict[str, Any]
    strategy_id: str


def choose(
    detection: dict[str, Any],
    *,
    strategy: str | None = None,
    scope: str | None = None,
    resource_type: str | None = None,
    policy: Policy = None,
) -> Choice:
    """Pick a candidate and a strategy. Ambiguity without a policy is a usage error."""
    candidates = [
        c
        for c in detection["candidates"]
        if (scope is None or c["scope"] == scope)
        and (resource_type is None or c["resource_type"] == resource_type)
    ]
    if not candidates:
        raise UsageError(f"nothing matching was detected at {detection['normalized_url']}")
    if strategy is not None:
        for candidate in candidates:
            if any(s["strategy_id"] == strategy for s in candidate["strategies"]):
                return Choice(candidate, strategy)
        raise UsageError(f"strategy {strategy!r} does not apply to {detection['normalized_url']}")
    for candidate in candidates:
        options = candidate["strategies"]
        if not options:
            continue
        if len(options) == 1:
            return Choice(candidate, options[0]["strategy_id"])
        if policy == "recommended":
            best = next(s for s in options if s["recommended"])
            return Choice(candidate, best["strategy_id"])
        listed = ", ".join(
            s["strategy_id"] + (" (recommended)" if s["recommended"] else "") for s in options
        )
        raise UsageError(
            f"several strategies apply to {candidate['canonical_url']}: {listed}; "
            "choose one with --strategy or pass --policy recommended"
        )
    detected = ", ".join(f"{c['resource_type']} ({c['scope']})" for c in candidates)
    raise UsageError(
        f"no installed strategy can save {detection['normalized_url']}; detected: {detected}"
    )


def slugify(text: str, *, max_length: int = 60) -> str:
    lowered = text.lower()
    out = []
    for char in lowered:
        if char in _TRANSLIT:
            out.append(_TRANSLIT[char])
        else:
            out.append(unicodedata.normalize("NFKD", char).encode("ascii", "ignore").decode())
    slug = re.sub(r"[^a-z0-9]+", "-", "".join(out)).strip("-")
    slug = slug[:max_length].rstrip("-")
    return slug


def default_name(candidate: dict[str, Any], title: str | None) -> str:
    for source in (title, candidate.get("title")):
        if source and (slug := slugify(source)):
            return slug
    parts = urlsplit(candidate["canonical_url"])
    host = (parts.hostname or "resource").removeprefix("www.")
    tail = [p for p in parts.path.split("/") if p][-1:] or []
    return slugify(" ".join([host, *tail])) or "project"


def draft_project(
    detection: dict[str, Any],
    choice: Choice,
    *,
    name: str | None = None,
    title: str | None = None,
    description: str | None = None,
    collection: str | None = None,
    options: dict[str, Any] | None = None,
    language: str | None = None,
) -> str:
    """YAML text of a new project file with a header comment."""
    candidate = choice.candidate
    lang = language or _locale_language()
    fallback = (candidate["resource_type"], candidate["resource_type"])
    label_en, label_ru = _LABELS.get(candidate["resource_type"], fallback)
    label = label_ru if lang == "ru" else label_en
    host = urlsplit(candidate["canonical_url"]).hostname
    final_title = title or candidate.get("title") or f"{label}: {host}"
    if description is None:
        if lang == "ru":
            description = (
                f"{label}: {candidate['canonical_url']}. Черновик описания — уточните его."
            )
        else:
            description = (
                f"{label}: {candidate['canonical_url']}. Draft description, please refine."
            )
    doc = CommentedMap()
    doc["maruvan"] = "1.0"
    doc["kind"] = "project"
    doc["name"] = name or default_name(candidate, title)
    doc["title"] = final_title
    doc["description"] = (
        LiteralScalarString(description + "\n") if "\n" in description else description
    )
    if collection:
        doc["collection"] = collection
    target = CommentedMap()
    target["url"] = candidate["canonical_url"]
    target["type"] = candidate["resource_type"]
    target["scope"] = candidate["scope"]
    doc["target"] = target
    strategy = CommentedMap()
    strategy["id"] = choice.strategy_id
    if options:
        strategy["options"] = CommentedMap(options)
    doc["strategy"] = strategy
    stamp = dt.datetime.now(dt.UTC).date().isoformat()
    doc.yaml_set_start_comment(
        f"Created by `maruvan project new` on {stamp} from {detection['input']}.\n"
        "Check the title and description before the first run."
    )
    yaml = YAML(typ="rt")
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    return buffer.getvalue()


def parse_set_options(items: list[str]) -> dict[str, Any]:
    """``KEY=VALUE`` pairs; values are read as YAML scalars (``true``, ``5``, ``[a, b]``)."""
    yaml = YAML(typ="safe", pure=True)
    result: dict[str, Any] = {}
    for item in items:
        key, sep, raw = item.partition("=")
        if not sep or not key.strip():
            raise UsageError(f"--set expects KEY=VALUE, got {item!r}")
        value = yaml.load(raw) if raw.strip() else ""
        result[key.strip()] = value
    return result


def _locale_language() -> str:
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if value:
            return "ru" if value.lower().startswith("ru") else "en"
    return "en"
