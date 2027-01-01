"""The recommendation, the pros and cons in two languages, and the estimates of detection
(FR-STR-04, FR-STR-15, FR-STR-16)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, ClassVar

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

import maruvan_schemas
import maruvan_strategies.browser as browsers
from conftest import DummyStrategy
from maruvan_core.describe import describe
from maruvan_core.detect import TRANSFER_RATE, _candidate_doc
from maruvan_core.plugin_api import (
    NEEDS_ACCOUNT,
    NEEDS_INSTALL,
    NEEDS_NOTHING,
    RATING_WEIGHTS,
    Assessment,
    Rating,
    ResourceCandidate,
    localized,
    points_of,
)
from maruvan_core.registry import discover_strategies
from maruvan_strategies.telegram import mtproto
from maruvan_strategies.web_site_http import WebSiteHttpOptions
from maruvan_strategies.wordpress.wparc import Wparc

STRATEGIES = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
CYRILLIC = re.compile("[а-яё]", re.IGNORECASE)


@pytest.fixture(autouse=True)
def _tools_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never the managed tools of the user."""
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))


def validate(schema: str, document: dict[str, Any]) -> None:
    Draft202012Validator(maruvan_schemas.load(schema)).validate(document)


def candidate(resource_type: str, url: str = "https://example.org/", **more: Any) -> Any:
    return ResourceCandidate(
        candidate_id="cnd_01JDX0A1B2C3D4E5F6G7H8J9KM",
        resource_type=resource_type,
        scope=more.pop("scope", "site"),
        canonical_url=url,
        confidence=0.9,
        **more,
    )


def assessed(found: Any, language: str = "en", rps: float = 2.0) -> dict[str, dict[str, Any]]:
    """The assessments of the built-in strategies by id, in the order of the document."""
    document = _candidate_doc(found, STRATEGIES, language, rps)
    validate(
        "detection",
        {
            "input": found.canonical_url,
            "normalized_url": found.canonical_url,
            "detected_at": "2026-12-22T10:00:00Z",
            "language": language,
            "candidates": [document],
        },
    )
    return {item["strategy_id"]: item for item in document["strategies"]}


def recommended(items: dict[str, dict[str, Any]]) -> str:
    [found] = [key for key, item in items.items() if item["recommended"]]
    return found


WORDPRESS = {"posts": 1240, "pages": 80, "media": 300, "comments": 5210}
CANDIDATES = {
    "file": candidate("file", "https://example.org/a.zip", scope="file"),
    "feed": candidate("feed", "https://example.org/feed", scope="channel"),
    "podcast": candidate(
        "feed.podcast",
        "https://example.org/feed",
        scope="channel",
        estimate={"posts": 20, "files": 21},
    ),
    "video": candidate("video", "https://www.youtube.com/watch?v=dQw4w9WgXcQ", scope="file"),
    "video channel": candidate("video.channel", "https://vkvideo.ru/@night", scope="channel"),
    "video playlist": candidate("video.playlist", "https://rutube.ru/plst/1/", scope="playlist"),
    "ftp": candidate("ftp", "ftp://example.org/", access={"level": "needs_auth"}),
    "gdrive": candidate("cloud.gdrive"),
    "gdrive form": candidate(
        "cloud.gdrive", access={"level": "needs_auth"}, attributes={"kind": "form"}
    ),
    "gdrive gone": candidate("cloud.gdrive", access={"level": "unavailable"}),
    "nextcloud": candidate("cloud.nextcloud", access={"level": "needs_auth"}),
    "yandex": candidate("cloud.yandex_disk", access={"level": "unavailable"}),
    "s3": candidate("storage.s3", estimate={"files": 0}),
    "takeout": candidate("export.google_takeout"),
    "mail": candidate("export.mail"),
    "web archive": candidate("export.warc"),
    "telegram export": candidate("export.telegram_desktop"),
    "wparc output": candidate("export.wparc"),
    "website mirror": candidate("export.mirror"),
    "ydiskarc output": candidate("export.ydiskarc"),
    "telegram": candidate(
        "telegram.channel",
        "https://t.me/example",
        scope="channel",
        access={"level": "public"},
        attributes={"preview": True},
        estimate={"last_message_id": 121},
    ),
    "page": candidate("web.page", "https://example.org/a", scope="page"),
    "website": candidate("website"),
    "javascript": candidate("website", attributes={"rendering": "javascript"}),
    "javascript page": candidate(
        "web.page",
        "https://example.org/a",
        scope="page",
        attributes={"rendering": "javascript"},
    ),
    "route page": candidate("web.page", "https://example.org/#/a", scope="page"),
    "wordpress": candidate("website.wordpress", estimate=WORDPRESS),
    "mediawiki": candidate(
        "website.mediawiki",
        "https://ru.wikipedia.org/",
        estimate={"pages": 20_000, "revisions": 90_000, "files": 10},
    ),
    "confluence": candidate("website.confluence"),
    "dokuwiki": candidate("website.dokuwiki"),
    "wikijs": candidate("website.wikijs"),
    "xwiki": candidate("website.xwiki"),
}


# --- FR-STR-04: the recommendation ------------------------------------------------------------


def test_fr_str_04_the_score_weighs_the_four_criteria() -> None:
    assert set(RATING_WEIGHTS) == {"completeness", "speed", "access", "reliability"}
    assert sum(RATING_WEIGHTS.values()) == pytest.approx(1.0)
    assert Rating(completeness=1, speed=1, reliability=1).score == 1
    assert Rating(completeness=0, speed=0, access=0, reliability=0).score == 0
    base = {"completeness": 0.5, "speed": 0.5, "access": 0.5, "reliability": 0.5}
    middle = Rating(**base).score
    for name in base:
        assert Rating(**{**base, name: 1.0}).score > middle, name
    with pytest.raises(ValidationError):
        Rating(completeness=1.1, speed=1, reliability=1)


def test_fr_str_04_the_rating_makes_the_score_and_old_plugins_give_their_own() -> None:
    rating = Rating(completeness=1, speed=0.5, reliability=0.5)
    assert Assessment(applicable=True, rating=rating).score == rating.score
    assert Assessment(applicable=True, score=0.1, rating=rating).score == rating.score
    old = Assessment(applicable=True, score=0.9)
    assert old.score == 0.9 and old.rating is None


def test_fr_str_04_every_built_in_strategy_is_rated() -> None:
    rated = set()
    for found in CANDIDATES.values():
        for strategy_id, item in assessed(found).items():
            assert set(item["rating"]) == set(RATING_WEIGHTS), strategy_id
            rated.add(strategy_id)
    assert rated == set(STRATEGIES)


def test_fr_str_04_the_best_one_comes_first_and_is_recommended() -> None:
    for name, found in CANDIDATES.items():
        items = assessed(found)
        scores = [item["score"] for item in items.values()]
        assert scores == sorted(scores, reverse=True), name
        assert recommended(items) == next(iter(items)), name


@pytest.mark.parametrize("name", ["wordpress", "mediawiki", "confluence", "dokuwiki", "xwiki"])
def test_fr_str_04_the_api_of_a_platform_wins_over_its_web_copy(name: str) -> None:
    items = assessed(CANDIDATES[name])
    assert {"web.site.http", "web.site.browser"} <= set(items)
    assert not recommended(items).startswith("web.site.")
    assert items["web.site.http"]["score"] > items["web.site.browser"]["score"]


def test_fr_str_04_a_strategy_without_an_account_is_recommended() -> None:
    items = assessed(CANDIDATES["telegram"])
    assert recommended(items) == "telegram.channel.preview"
    account = items["telegram.channel.mtproto"]
    assert account["rating"]["completeness"] > 0.9  # it saves more, and still
    assert account["rating"]["access"] <= NEEDS_ACCOUNT


def test_fr_str_04_a_closed_channel_leaves_only_the_account() -> None:
    closed = candidate(
        "telegram.channel", "https://t.me/+AbCdEf123", access={"level": "needs_auth"}
    )
    assert list(assessed(closed)) == ["telegram.channel.mtproto"]


@pytest.mark.parametrize(
    ("installed", "expected"), [(True, "web.page.browser"), (False, "web.site.http")]
)
def test_fr_str_04_a_missing_browser_changes_the_recommendation(
    monkeypatch: pytest.MonkeyPatch, installed: bool, expected: str
) -> None:
    monkeypatch.setattr(browsers, "playwright_installed", lambda: installed)
    items = assessed(CANDIDATES["page"])
    assert recommended(items) == expected
    access = items["web.page.browser"]["rating"]["access"]
    assert access == (NEEDS_NOTHING if installed else NEEDS_INSTALL)


@pytest.mark.parametrize(
    ("name", "installed", "expected"),
    [
        ("website", True, "web.site.http"),
        ("website", False, "web.site.http"),
        ("javascript", True, "web.site.browser"),
        ("javascript", False, "web.site.http"),  # with a warning: the pages will be empty
        ("javascript page", True, "web.page.browser"),
        ("javascript page", False, "web.site.http"),
    ],
)
def test_fr_det_13_the_browser_is_recommended_only_where_it_is_needed(
    monkeypatch: pytest.MonkeyPatch, name: str, installed: bool, expected: str
) -> None:
    monkeypatch.setattr(browsers, "playwright_installed", lambda: installed)
    items = assessed(CANDIDATES[name])
    assert recommended(items) == expected
    warned = any("almost without text" in text for text in items["web.site.http"]["warnings"])
    assert warned == name.startswith("javascript")


def test_fr_str_04_a_missing_tool_lowers_the_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert not Wparc.status().usable
    items = assessed(CANDIDATES["wordpress"])
    assert items["cms.wordpress.api"]["rating"]["access"] == NEEDS_INSTALL
    assert items["cms.wordpress.api"]["warnings"]
    # one command installs it, and the web copy of a platform loses much more
    assert recommended(items) == "cms.wordpress.api"


def test_fr_str_04_a_plugin_without_a_rating_competes_by_its_score() -> None:
    found = CANDIDATES["wordpress"]
    strategies: dict[str, Any] = {**STRATEGIES, DummyStrategy.id: DummyStrategy}
    document = _candidate_doc(found, strategies, "en", 2.0)
    plugin = next(s for s in document["strategies"] if s["strategy_id"] == DummyStrategy.id)
    assert plugin["score"] == 0.9 and "rating" not in plugin
    assert plugin["pros"] == [] and "estimate" not in plugin


# --- FR-STR-15: pros and cons in Russian and English ------------------------------------------


@pytest.mark.parametrize("strategy_id", sorted(STRATEGIES))
def test_fr_str_15_texts_are_in_both_languages(strategy_id: str) -> None:
    cls = STRATEGIES[strategy_id]
    for name in ("title", "description"):
        texts = getattr(cls, name)
        assert set(texts) == {"ru", "en"} and all(texts.values()), name
    for name in ("pros", "cons"):
        points = points_of(cls, name)  # type: ignore[arg-type]
        assert set(points) == {"ru", "en"}, name
        assert points["ru"] and len(points["ru"]) == len(points["en"]), name
        assert all(CYRILLIC.search(text) for text in points["ru"]), name
        assert not any(CYRILLIC.search(text) for text in points["en"]), name


@pytest.mark.parametrize("name", sorted(CANDIDATES))
def test_fr_str_15_the_assessment_speaks_the_language_asked_for(name: str) -> None:
    english, russian = assessed(CANDIDATES[name], "en"), assessed(CANDIDATES[name], "ru")
    assert list(english) == list(russian)  # the language changes no recommendation
    for strategy_id, item in english.items():
        other = russian[strategy_id]
        for kind in ("pros", "cons", "warnings"):
            assert len(item[kind]) == len(other[kind]), (strategy_id, kind)
            assert not any(CYRILLIC.search(text) for text in item[kind]), (strategy_id, kind)
        for kind in ("pros", "cons"):
            assert all(CYRILLIC.search(text) for text in other[kind]), (strategy_id, kind)


@pytest.mark.parametrize("language", ["hy", "fr", "de"])
@pytest.mark.parametrize("name", sorted(CANDIDATES))
def test_fr_str_15_the_assessment_speaks_the_languages_of_the_catalogs(
    name: str, language: str
) -> None:
    """Also a text with a number in it, such as the warning about a big site. What a tool says
    about itself is English for everyone."""
    english, other = assessed(CANDIDATES[name], "en"), assessed(CANDIDATES[name], language)
    russian = assessed(CANDIDATES[name], "ru")
    assert list(english) == list(other)
    for strategy_id, item in english.items():
        for kind in ("pros", "cons", "warnings"):
            three = (item[kind], russian[strategy_id][kind], other[strategy_id][kind])
            left = [en for en, ru, text in zip(*three, strict=True) if en != ru and en == text]
            assert left == [], (strategy_id, kind)


def test_fr_str_15_the_points_of_the_candidate_follow_those_of_the_strategy() -> None:
    copy = assessed(CANDIDATES["wordpress"])["web.site.http"]
    always = points_of(STRATEGIES["web.site.http"], "cons")["en"]
    assert copy["cons"][: len(always)] == always
    more = copy["cons"][len(always) :]
    assert "API" in more[0] and "more requests than estimated" in more[1]


def test_fr_str_15_a_text_falls_back_to_english_then_to_what_there_is() -> None:
    assert localized({"ru": "да", "en": "yes"}, "ru") == "да"
    assert localized({"en": "yes"}, "ru") == "yes"
    assert localized({"de": "ja"}, "ru") == "ja"
    assert localized("as it is", "ru") == "as it is"
    assert localized({"ru": "Записи", "en": "Posts"}, "de") == "Beiträge"  # of the catalog
    assert localized({"en": "Posts", "de": "Artikel"}, "de") == "Artikel"  # of the plugin
    assert localized({"ru": "да", "en": "yes"}, "fr") == "yes"


def test_fr_str_15_a_plugin_may_give_one_language_or_none() -> None:
    class OneLanguage(DummyStrategy):
        pros: ClassVar[dict[str, tuple[str, ...]]] = {"en": ("Fast",)}

        def assess(self, candidate: ResourceCandidate) -> Assessment:
            return Assessment(applicable=True, score=0.5, pros=["Fast", "Small"])

    document = _candidate_doc(CANDIDATES["wordpress"], {OneLanguage.id: OneLanguage}, "ru", 2.0)
    [item] = document["strategies"]
    assert item["pros"] == ["Fast", "Small"]  # not twice
    assert points_of(DummyStrategy, "pros") == {}


def test_fr_str_15_describe_lists_pros_and_cons() -> None:
    document = describe()
    validate("describe", document)
    for item in document["strategies"]:
        cls = STRATEGIES[item["id"]]
        assert item["pros"] == points_of(cls, "pros") and item["cons"] == points_of(cls, "cons")


# --- FR-STR-16: requests and time -------------------------------------------------------------


def test_fr_str_16_wordpress_counts_requests_of_both_ways() -> None:
    items = assessed(CANDIDATES["wordpress"])
    api, copy = items["cms.wordpress.api"]["estimate"], items["web.site.http"]["estimate"]
    # the index and ping, 13 + 1 + 3 + 53 list pages of 100 records, 300 files
    assert api["requests"] == 2 + 13 + 1 + 3 + 53 + 300
    assert copy["requests"] == 1240 + 80 + 300 and copy["pages"] == 1320
    assert api["duration_s"] == 186 and copy["duration_s"] == 810  # two requests a second


def test_fr_str_16_the_time_follows_the_rate_of_the_project() -> None:
    slow = assessed(CANDIDATES["wordpress"], rps=0.5)["cms.wordpress.api"]["estimate"]
    assert slow["duration_s"] == 744


def test_fr_str_16_a_file_counts_its_size() -> None:
    size = 5_000_000_000
    found = candidate("file", "https://example.org/a.zip", scope="file", estimate={"bytes": size})
    estimate = assessed(found)["file.http"]["estimate"]
    assert estimate["requests"] == 1 and estimate["bytes"] == size
    assert estimate["duration_s"] == size / TRANSFER_RATE + 1


def test_fr_str_16_telegram_counts_pages_and_batches() -> None:
    items = assessed(CANDIDATES["telegram"])
    preview = items["telegram.channel.preview"]["estimate"]
    account = items["telegram.channel.mtproto"]["estimate"]
    assert preview["requests"] == 7 and preview["duration_s"] == 4
    assert account["requests"] == 2 and account["duration_s"] == 2  # a second per batch


def test_fr_str_16_a_wiki_over_the_limit() -> None:
    items = assessed(CANDIDATES["mediawiki"])
    limit = WebSiteHttpOptions().max_pages
    api, copy = items["wiki.mediawiki.api"], items["web.site.http"]
    assert api["estimate"]["requests"] > limit and api["estimate"]["pages"] == 20_000
    assert copy["estimate"]["requests"] == limit + 10
    for item in (api, copy):
        assert any(f"max_pages={limit}" in text for text in item["warnings"])


def test_fr_str_16_an_unknown_number_is_left_out() -> None:
    for name in ("website", "page", "confluence", "nextcloud", "gdrive"):
        for strategy_id, item in assessed(CANDIDATES[name]).items():
            assert "estimate" not in item, strategy_id


def test_fr_str_16_a_missing_telethon_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mtproto.port, "telethon_installed", lambda: False)
    item = assessed(CANDIDATES["telegram"])["telegram.channel.mtproto"]
    assert item["rating"]["access"] < NEEDS_ACCOUNT
    assert any("Telethon" in text for text in item["warnings"])
