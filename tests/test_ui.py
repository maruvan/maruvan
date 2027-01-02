"""The sources of the pages (``ui/``, ADR-0040): the types of the API, the built pages in the
package, the languages (AC-15, NFR-I18N-01, NFR-I18N-02) and the checks of the sources."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from maruvan_core import drafts, errors, feed, package_files, usage
from maruvan_core.languages import LANGUAGES
from maruvan_core.limits import LIMIT_OPTIONS
from maruvan_core.registry import discover_strategies
from maruvan_core.view_texts import RU
from maruvan_schemas import load
from maruvan_strategies.video.strategy import NOT_GIVEN
from maruvan_strategies.video.ytdlp import REASONS

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
BUILT = ROOT / "packages/maruvan-cli/src/maruvan_cli/serve/ui"
SOURCES = ("index.html", "package-lock.json", "vite.config.ts", "public", "src")
"""What ``vite.config.ts`` builds from, and what its digest covers."""
FORMS = {
    "en": {"one", "other"},
    "ru": {"one", "few", "many", "other"},
    "hy": {"one", "other"},
    "fr": {"one", "many", "other"},
    "de": {"one", "other"},
}
"""The plural forms of a language (CLDR)."""
PLURAL = re.compile(r"_(one|few|many|other)$")
BY_NAME = ("type", "scope", "entities", "state", "capture_status", "phase", "limit", "option",
           "skipped", "error", "feed_kind", "feed_media", "file_type", "medium",
           "service", "role", "record_type", "level", "kind", "platform", "change",
           "usage_part", "usage_kind", "video_role", "video_fact")  # fmt: skip
"""Groups looked up by a name that the server sends."""
CHOSEN = {f"choice.{name}" for name in ("completeness", "speed", "access", "reliability")}


def texts(language: str) -> dict[str, str]:
    def flat(group: dict[str, Any], prefix: str = "") -> dict[str, str]:
        found: dict[str, str] = {}
        for key, value in group.items():
            if isinstance(value, dict):
                found |= flat(value, f"{prefix}{key}.")
            else:
                found[prefix + key] = value
        return found

    return flat(json.loads((UI / f"src/locales/{language}.json").read_text(encoding="utf-8")))


def source() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((UI / "src").rglob("*.ts*"))
        if path.name != "schema.ts"
    )


# --- languages ----------------------------------------------------------------------------


def test_fr_ui_06_the_pages_have_the_languages_of_the_core() -> None:
    assert {path.stem for path in (UI / "src/locales").glob("*.json")} == set(LANGUAGES)


@pytest.mark.parametrize("language", LANGUAGES)
def test_ac_15_a_language_has_every_text(language: str) -> None:
    found = texts(language)
    assert {PLURAL.sub("", key) for key in found} == {PLURAL.sub("", key) for key in texts("en")}
    assert not [key for key, text in found.items() if not text.strip()]


@pytest.mark.parametrize("language", LANGUAGES)
def test_nfr_i18n_01_plural_forms_are_complete(language: str) -> None:
    forms: dict[str, set[str]] = {}
    for key in texts(language):
        found = PLURAL.search(key)
        if found:
            forms.setdefault(key[: found.start()], set()).add(found[1])
    assert forms
    assert {key: found for key, found in forms.items() if found != FORMS[language]} == {}


@pytest.mark.parametrize("language", LANGUAGES)
def test_nfr_i18n_02_translations_have_the_same_fields(language: str) -> None:
    def fields(language: str) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for key, text in texts(language).items():
            names = set(re.findall(r"\{\{(\w+)", text))
            found.setdefault(PLURAL.sub("", key), set()).update(names)
        return found

    assert fields(language) == fields("en")


def test_nfr_i18n_01_no_text_is_left_over() -> None:
    """TypeScript refuses a text that is not in the resources; this is the other way round."""
    code = source()
    built = [re.escape(start) for start in re.findall(r"`([a-z_]+\.[a-z_]*)\$\{", code)]
    assert built, "t(`theme.${one}`) and the like"
    unused = [
        key
        for key in {PLURAL.sub("", key) for key in texts("en")}
        if key.split(".")[0] not in BY_NAME
        and f'"{key}"' not in code
        and key not in CHOSEN
        and not any(re.match(start, key) for start in built if start != r"choice\.")
    ]
    assert sorted(unused) == []


def test_nfr_i18n_01_names_from_the_server_have_a_text() -> None:
    named = {PLURAL.sub("", key) for key in texts("en")}
    types = set(drafts._LABELS)
    for entry in discover_strategies():
        types |= entry.strategy.resource_types
    assert types - set(drafts._LABELS) == set(), "drafts.py has no name for them"
    entity = load("entity")["properties"]["kind"]["enum"]
    project = load("project")
    scopes = project["$defs"]["target"]["properties"]["scope"]["enum"]
    roles = load("manifest")["properties"]["artifacts"]["items"]["properties"]["role"]["enum"]
    records = ["warcinfo", "response", "resource", "request", "metadata", "revisit",
               "conversion", "continuation"]  # fmt: skip
    states = ["queued", "running", "completed", "partial", "failed", "cancelled", "paused",
              "awaiting_input", "interrupted"]  # fmt: skip
    classes = {
        cls.error_class
        for cls in vars(errors).values()
        if isinstance(cls, type) and issubclass(cls, errors.MaruvanError)
    }
    limits = {option for options in LIMIT_OPTIONS.values() for option in options}
    wanted = [
        *(f"type.{re.sub(r'[^A-Za-z0-9]+', '_', name)}" for name in types),
        *(f"entities.{name}" for name in entity),
        *(f"scope.{name}" for name in scopes),
        *(f"state.{name}" for name in states),
        *(f"capture_status.{name}" for name in ("complete", "partial", "failed")),
        *(f"error.{name}.{part}" for name in classes for part in ("title", "action")),
        *(f"{group}.{name}" for group in ("limit", "option") for name in limits),
        *(f"role.{name}" for name in {*roles, *package_files.ROLES.values()}),
        *(f"record_type.{name}" for name in records),
        *(f"usage_part.{name}" for name in usage.PARTS),
        *(f"usage_kind.{name}" for name in usage.KINDS),
        *(f"level.{name}" for name in ("warning", "error")),
        *(f"feed_kind.{name}" for name in feed.FILTERS),
        *(f"feed_media.{name}" for name in {*feed.KINDS.values()}),
        *(f"medium.{name}" for name in {*feed.KINDS, *feed.KINDS.values(), "other"}),
    ]
    assert [name for name in wanted if name not in named] == []


def test_nfr_i18n_01_why_a_video_did_not_come_has_a_text() -> None:
    named = texts("en")
    fatal = {"bot_check", "disk_full", "rate_limited"}  # these end the run
    failed = {name for name, _ in REASONS} - NOT_GIVEN - fatal - {"gone"}
    wanted = {
        *NOT_GIVEN,
        "gone",
        "live",
        *(f"failed_{name}" for name in {*failed, "failed", "no_file"}),
    }
    assert {name for name in wanted if f"skipped.{name}" not in named} == set()


def test_nfr_i18n_01_the_plain_view_is_translated() -> None:
    """Every text that ``view.py`` passes through ``self.t`` has a translation."""
    code = (ROOT / "packages/maruvan-core/src/maruvan_core/view.py").read_text(encoding="utf-8")
    used = set(re.findall(r"""self\.t\(\s*["']([^"']+)["']\s*\)""", code))
    assert len(used) > 15
    assert used - set(RU) == set()
    assert set(load("entity")["properties"]["kind"]["enum"]) <= set(RU)


# --- what is made from the sources --------------------------------------------------------


def test_the_types_of_the_api_are_up_to_date() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from gen_api_types import OUTPUT, render
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    assert OUTPUT.read_text(encoding="utf-8") == render(), "run scripts/gen_api_types.py"


def test_the_built_pages_are_up_to_date() -> None:
    """The digest that ``vite.config.ts`` writes into ``build.json`` next to the pages."""
    files = sorted(
        path.relative_to(UI).as_posix()
        for name in SOURCES
        for path in ([UI / name] if (UI / name).is_file() else (UI / name).rglob("*"))
        if path.is_file() and not path.name.startswith(".")
    )
    digest = hashlib.sha256()
    for name in files:
        text = (UI / name).read_text(encoding="utf-8").replace("\r\n", "\n")
        digest.update(f"{name}\0{text}\0".encode())
    built = json.loads((BUILT / "build.json").read_text(encoding="utf-8"))
    assert built["sources_sha256"] == digest.hexdigest(), "run `npm run build` in ui/"


def test_nfr_sec_02_the_pages_load_nothing_from_elsewhere() -> None:
    page = (BUILT / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'(?:src|href)="([^"]+)"', page)
    assert not re.search(r'(?:src|href)="(?!/)', page)
    assert not re.search(r"<script(?![^>]*\bsrc=)|<style|\sstyle=|\son\w+=", page)
    styles = "".join(path.read_text(encoding="utf-8") for path in BUILT.rglob("*.css"))
    assert "url(" not in styles and "@import" not in styles


def test_the_licenses_of_the_bundle_are_with_it() -> None:
    """ADR-0001: every npm package that is built into the pages has a license of the list."""
    allowed = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "ISC"}
    text = (BUILT / "licenses.txt").read_text(encoding="utf-8")
    found = dict(re.findall(r"^(@?[\w./-]+) [\d.]+ \((.+)\)$", text, re.MULTILINE))
    wanted = json.loads((UI / "package.json").read_text(encoding="utf-8"))["dependencies"]
    assert set(wanted) <= set(found)
    assert set(found.values()) <= allowed


@pytest.mark.skipif(
    shutil.which("npm") is None or not (UI / "node_modules").is_dir(),
    reason="the packages of ui/ are not installed: npm ci --ignore-scripts",
)
@pytest.mark.parametrize("script", ["check", "test"])
def test_the_sources_pass_their_own_checks(script: str) -> None:
    result = subprocess.run(
        ["npm", "run", script], cwd=UI, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_resource_type_is_named_in_a_draft() -> None:
    for name, labels in drafts._LABELS.items():
        assert len(labels) == 2 and all(labels), name
        candidate = {"resource_type": name, "canonical_url": "https://example.org/a"}
        title, description = drafts.draft_texts(candidate, language="ru")
        assert title == f"{labels[1]}: example.org"
        assert description == f"{labels[1]}: https://example.org/a."
