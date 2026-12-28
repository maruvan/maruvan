"""Choosing a strategy from detection and drafting ``project.yaml`` (FR-PRJ-06, FR-CLI-02)."""

from __future__ import annotations

import datetime as dt
import io
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import LiteralScalarString

from .detect import page_candidate
from .errors import UsageError
from .exitcodes import ExitCode, combine
from .languages import locale_language
from .linklists import Link
from .plugin_api import Strategy, localized
from .project import ProjectFileError, parse_project_text, validate_project
from .templates import Template, fill

Policy = Literal["recommended", "warc-only", "ask"] | None
"""How to choose when several strategies apply (FR-RUL-03). ``ask`` and None stop with the
list of options; ``recommended`` takes the recommended strategy; ``warc-only`` takes a plain
web capture (a ``web.*`` strategy, or ``file.http`` that keeps the file only in WARC)."""
POLICIES = ("recommended", "warc-only", "ask")
Asker = Callable[[dict[str, Any], dict[str, Any]], str | None]
"""Asks the user to choose among the strategies of a candidate (FR-CLI-12): gets the
detection and the candidate, returns a ``strategy_id`` of the candidate, or ``None`` when
the user chooses none."""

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
    "telegram.group": ("Telegram group", "Группа Telegram"),
    "telegram.chat": ("Telegram chat", "Чат Telegram"),
    "telegram.post": ("Telegram post", "Пост в Telegram"),
    "telegram.account": ("Telegram account", "Аккаунт Telegram"),
    "cloud.yandex_disk": ("Yandex.Disk public resource", "Публичный ресурс Яндекс.Диска"),
    "cloud.gdrive": ("Google Drive resource", "Ресурс Google Drive"),
    "cloud.nextcloud": ("Nextcloud public share", "Публичная ссылка Nextcloud"),
    "ftp": ("FTP folder", "Папка на FTP-сервере"),
    "storage.s3": ("Public S3 bucket", "Публичный бакет S3"),
    "export.google_takeout": ("Google Takeout export", "Выгрузка Google Takeout"),
    "export.mail": ("Mail archive", "Архив почты"),
}


DRAFT_NOTE = {
    "en": "Draft description, please refine.",
    "ru": "Черновик описания — уточните его.",
}


@dataclass(frozen=True)
class Choice:
    candidate: dict[str, Any]
    strategy_id: str
    options: dict[str, Any] = field(default_factory=dict)
    """Strategy options the policy implies, such as ``payload_policy`` for ``warc-only``."""


class AmbiguousChoice(UsageError):
    """Several strategies apply and no policy picks one: the user chooses (FR-CLI-02)."""

    def __init__(self, message: str, candidate: dict[str, Any]) -> None:
        super().__init__(message)
        self.candidate = candidate


def choose(
    detection: dict[str, Any],
    *,
    strategy: str | None = None,
    scope: str | None = None,
    resource_type: str | None = None,
    policy: Policy = None,
    ask: Asker | None = None,
    template: Template | None = None,
) -> Choice:
    """Pick a candidate and a strategy.

    Several strategies and no policy that picks one: ``ask`` lets the user choose in the
    terminal (FR-CLI-12); without it, or when the user chooses none, it is a usage error
    with the list (FR-CLI-02).

    The scope ``page`` is what the address itself shows, never the site around it: see
    :func:`_at_address`.

    A ``template`` (FR-PRJ-11) picks among the candidates that it suits, and its strategy when
    it names one.
    """
    if template is not None:
        scope = scope or template.scope
        if strategy and template.strategy and strategy != template.strategy:
            raise UsageError(
                f"the template {template.name} is for the strategy {template.strategy}, not "
                f"{strategy}"
            )
        strategy = strategy or template.strategy
    candidates = [
        c
        for c in (_at_address(detection) if scope == "page" else detection["candidates"])
        if (scope is None or scope == "page" or c["scope"] == scope)
        and (resource_type is None or c["resource_type"] == resource_type)
    ]
    if not candidates:
        message = f"nothing matching was detected at {detection['normalized_url']}"
        if scope == "page" and detection["candidates"]:
            whole = detection["candidates"][0]
            message = (
                f"{detection['normalized_url']} is not one page but a whole "
                f"{whole['scope']} ({whole['resource_type']}): save it as a project of its own"
            )
        if detection.get("connection_lost"):
            message += ": the connection to the site broke off; try again"
        problem = detection.get("tls_problem")
        if problem and detection.get("tls_verify") is not False:
            message += (
                f": the server certificate failed the check ({problem}); to save the site "
                "anyway, pass --no-tls-verify or set network.tls_verify: false in the project"
            )
        raise UsageError(message)
    if template is not None:
        found = ", ".join(f"{c['resource_type']} ({c['scope']})" for c in candidates)
        candidates = [c for c in candidates if template.suits(c["resource_type"])]
        if not candidates:
            raise UsageError(
                f"the template {template.name} is for {', '.join(template.types)}, and "
                f"{detection['normalized_url']} is {found}"
            )
    if strategy is not None:
        for candidate in candidates:
            if any(s["strategy_id"] == strategy for s in candidate["strategies"]):
                return Choice(candidate, strategy)
        raise UsageError(f"strategy {strategy!r} does not apply to {detection['normalized_url']}")
    if policy == "warc-only":
        return _warc_only(detection, candidates)
    for candidate in candidates:
        options = candidate["strategies"]
        if not options:
            continue
        if len(options) == 1:
            return Choice(candidate, options[0]["strategy_id"])
        if policy == "recommended":
            best = next(s for s in options if s["recommended"])
            return Choice(candidate, best["strategy_id"])
        if ask is not None:
            picked = ask(detection, candidate)
            if picked is not None and any(s["strategy_id"] == picked for s in options):
                return Choice(candidate, picked)
        listed = ", ".join(
            s["strategy_id"] + (" (recommended)" if s["recommended"] else "") for s in options
        )
        raise AmbiguousChoice(
            f"several strategies apply to {candidate['canonical_url']}: {listed}; "
            "choose one with --strategy or pass --policy recommended",
            candidate,
        )
    detected = ", ".join(f"{c['resource_type']} ({c['scope']})" for c in candidates)
    raise UsageError(
        f"no installed strategy can save {detection['normalized_url']}; detected: {detected}"
    )


def _at_address(detection: dict[str, Any]) -> list[dict[str, Any]]:
    """The page, file or post at the address of the link (FR-AGT-09).

    The home page of a site is found as the site, and a post of a messenger has no strategy
    of its own: both are saved as a web page. A channel or a folder is not a page, and only
    the user can say that all of it is wanted.
    """
    found: list[dict[str, Any]] = detection["candidates"]
    own = [c for c in found if c["scope"] in ("page", "file", "post")]
    if any(c["strategies"] for c in own):
        return own
    around = next((c for c in found if c["scope"] in ("post", "site")), None)
    if around is None:
        return own
    address = (
        around["canonical_url"]
        if around["scope"] == "post"
        else detection.get("final_url") or detection["normalized_url"]
    )
    language = detection.get("language") or locale_language()
    return [page_candidate(address, around.get("title"), language)]


def _warc_only(detection: dict[str, Any], candidates: list[dict[str, Any]]) -> Choice:
    """A plain web capture: the first candidate with a ``web.*`` strategy or ``file.http``."""
    for candidate in candidates:
        options = candidate["strategies"]
        web = [s for s in options if s["strategy_id"].startswith("web.")]
        if web:
            best = next((s for s in web if s["recommended"]), None) or next(
                (s for s in web if s["strategy_id"] == "web.site.http"), web[0]
            )
            return Choice(candidate, best["strategy_id"])
        if any(s["strategy_id"] == "file.http" for s in options):
            return Choice(candidate, "file.http", {"payload_policy": "warc-only"})
    raise UsageError(
        f"no web capture strategy applies to {detection['normalized_url']} (--policy warc-only)"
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


def draft_texts(
    candidate: dict[str, Any], *, title: str | None = None, language: str | None = None
) -> tuple[str, str]:
    """Title and description of a new project, for a person to change."""
    known = _LABELS.get(candidate["resource_type"])
    label = (
        localized({"en": known[0], "ru": known[1]}, language or locale_language())
        if known
        else candidate["resource_type"]
    )
    url = candidate["canonical_url"]
    return (
        title or candidate.get("title") or f"{label}: {urlsplit(url).hostname}",
        f"{label}: {url}.",
    )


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
    proxy: str | None = None,
    made_by: str = "maruvan project new",
    template: Template | None = None,
    only_options: bool = False,
) -> str:
    """YAML text of a new project file with a header comment that names the command
    ``made_by``.

    ``proxy`` is the proxy detection went through: the capture uses it too, from
    ``network.proxy`` (FR-DET-17). A proxy with a password is written as
    ``${MARUVAN_PROXY}``: a project file never keeps a password.

    The sections of a ``template`` go into it as they are written there (FR-PRJ-11);
    ``options`` go over those of the template, or in their place with ``only_options``.
    """
    candidate = choice.candidate
    host = urlsplit(candidate["canonical_url"]).hostname
    final_title, draft = draft_texts(candidate, title=title, language=language)
    if description is None:
        # nobody saw this text yet: the file says so (the interface shows it in a field)
        description = f"{draft} {localized(DRAFT_NOTE, language or locale_language())}"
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
    network = CommentedMap()
    notes: list[str] = []
    if detection.get("tls_verify") is False:
        # detected with --no-tls-verify on a certificate that failed the check (FR-NET-03)
        network["tls_verify"] = False
        problem = detection.get("tls_problem") or "the certificate check failed"
        notes += [
            f"The certificate of {host} failed the check on {stamp}: {problem}.",
            "The check is off, so the capture cannot prove it came from the real site.",
        ]
    if proxy:
        network["proxy"] = project_proxy(proxy)
        if network["proxy"] != proxy:
            notes.append(PROXY_PASSWORD_NOTE)
    if network:
        doc["network"] = network
        if notes:
            doc.yaml_set_comment_before_after_key("network", before="\n".join(notes))
    doc.yaml_set_start_comment(
        f"Created by `{made_by}` on {stamp} from {detection['input']}"
        + (f"\nwith the template {template.name}.\n" if template else ".\n")
        + "Check the title and description before the first run."
    )
    yaml = YAML(typ="rt")
    yaml.width = 4096
    yaml.indent(mapping=2, sequence=4, offset=2)
    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    text = buffer.getvalue()
    if template is not None:
        text = fill(text, template, options=options, only_options=only_options)
    return text


PROXY_ENV = "MARUVAN_PROXY"
PROXY_PASSWORD_NOTE = (
    f"The proxy has a password, which a project file must not keep: set {PROXY_ENV} "
    "to the proxy URL before the run."
)


def project_proxy(proxy: str) -> str:
    """The proxy as a project keeps it: ``${MARUVAN_PROXY}`` for one with a password."""
    return f"${{{PROXY_ENV}}}" if urlsplit(proxy).password else proxy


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


_UNAVAILABLE = {
    "not_found": ExitCode.UNAVAILABLE,
    "gone": ExitCode.UNAVAILABLE,
    "unreachable": ExitCode.UNAVAILABLE,
    "tls_error": ExitCode.UNAVAILABLE,
    "blocked": ExitCode.BLOCKED,
}


@dataclass
class DraftBatch:
    """Result of ``project new --from-file``: one entry per link (FR-PRJ-09)."""

    created: list[dict[str, Any]] = field(default_factory=list)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)
    """Links with several strategies and no policy to pick one: the cards to choose from."""
    failed: list[dict[str, Any]] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        codes = [int(item["exit_code"]) for item in self.failed]
        codes += [int(ExitCode.USAGE)] * len(self.ambiguous)
        codes += [
            int(ExitCode.INVALID)
            for item in self.created
            if any(p["severity"] == "error" for p in item["problems"])
        ]
        return combine(codes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "created": self.created,
            "ambiguous": self.ambiguous,
            "failed": self.failed,
        }


def draft_projects(
    links: Sequence[Link],
    detections: Sequence[dict[str, Any]],
    directory: Path,
    strategies: Mapping[str, type[Strategy]],
    *,
    policy: Policy = None,
    scope: str | None = None,
    collection: str | None = None,
    force: bool = False,
    language: str | None = None,
    proxy: str | None = None,
    ask: Asker | None = None,
    template: Template | None = None,
) -> DraftBatch:
    """Write ``DIRECTORY/<name>.yaml`` for every link that has one strategy to use.

    Names come from the ``name`` of the list, the title or the link; a name used twice
    gets ``-2``, ``-3``. An existing file is kept unless ``force`` is given.
    """
    batch = DraftBatch()
    taken: set[str] = set()
    for link, detection in zip(links, detections, strict=True):
        where = {"input": link.url, "line": link.line}
        if "error" in detection:
            batch.failed.append(
                {**where, "error": detection["error"], "exit_code": int(ExitCode.USAGE)}
            )
            continue
        try:
            choice = choose(detection, scope=scope, policy=policy, ask=ask, template=template)
        except AmbiguousChoice as exc:
            batch.ambiguous.append(
                {
                    **where,
                    "normalized_url": detection["normalized_url"],
                    "message": str(exc),
                    "candidates": detection["candidates"],
                }
            )
            continue
        except UsageError as exc:
            code = ExitCode.USAGE
            if not detection["candidates"]:
                code = _UNAVAILABLE.get(detection["availability"], ExitCode.USAGE)
            batch.failed.append({**where, "error": str(exc), "exit_code": int(code)})
            continue
        base = (slugify(link.name) if link.name else "") or default_name(
            choice.candidate, link.title
        )
        name, number = base, 1
        while name in taken:
            number += 1
            name = f"{base}-{number}"
        taken.add(name)
        path = directory / f"{name}.yaml"
        if path.exists() and not force:
            batch.failed.append(
                {
                    **where,
                    "error": f"{path} exists; use --force to overwrite",
                    "exit_code": int(ExitCode.CONFLICT),
                }
            )
            continue
        text = draft_project(
            detection,
            choice,
            name=name,
            title=link.title,
            collection=collection,
            options=choice.options or None,
            language=language,
            proxy=proxy,
            template=template,
        )
        try:
            problems = validate_project(parse_project_text(text), strategies)
        except ProjectFileError as exc:
            problems = exc.problems
        try:
            directory.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"cannot write {path}: {exc.strerror or exc}") from exc
        batch.created.append(
            {
                **where,
                "path": str(path),
                "name": name,
                "title": draft_texts(choice.candidate, title=link.title)[0],
                "url": choice.candidate["canonical_url"],
                "scope": choice.candidate["scope"],
                "strategy": choice.strategy_id,
                "problems": [p.to_dict() for p in problems],
            }
        )
    return batch
