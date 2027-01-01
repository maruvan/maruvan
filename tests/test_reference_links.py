"""The reference links (AC-02) and the script that measures with them. No test asks the sites."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from maruvan_core.detect import normalize_url
from maruvan_core.registry import discover_strategies

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/measure_detection.py"
MVP = {
    "cloud.gdrive",
    "cloud.yandex_disk",
    "file",
    "telegram.channel",
    "telegram.post",
    "telegram.account",
    "web.page",
    "website",
    "website.wordpress",
}


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_detection", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["measure_detection"] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


measure = load()
LINKS = measure.read_links(measure.LINKS)


def document(*found: str, availability: str = "available") -> dict[str, Any]:
    pairs = [one.split("/") for one in found]
    return {
        "availability": availability,
        "candidates": [{"resource_type": kind, "scope": scope} for kind, scope in pairs],
    }


def result(*found: str, seconds: float = 1.0, availability: str = "available") -> Any:
    link = measure.Link("https://example.org/", "website")
    return measure.result_of(link, document(*found, availability=availability), seconds)


def test_ac_02_there_are_enough_links_of_the_first_types() -> None:
    assert sum(link.type in MVP for link in LINKS) >= 200
    for kind in MVP:
        assert any(link.type == kind for link in LINKS), kind


def test_ac_02_every_link_is_an_address_of_its_own() -> None:
    addresses = [normalize_url(link.url) for link in LINKS]
    shortened = {"https://t.me/durov", "https://t.me/telegram"}  # also as @name and without https
    twice = {address for address in addresses if addresses.count(address) > 1}
    assert twice <= shortened


def test_ac_02_every_type_is_one_that_maruvan_has() -> None:
    saved = {kind for entry in discover_strategies() for kind in entry.strategy.resource_types}
    known = saved | {"telegram.post", "telegram.account"}  # recognized, and saved as a channel
    for link in LINKS:
        for kind in filter(None, (link.type, link.site)):
            assert kind in known or any(kind.startswith(f"{one}.") for one in known), kind
        assert link.scope in (None, "file", "folder", "document"), link
        assert (link.site is not None) == (link.type == "web.page"), link


def test_a_page_is_right_only_with_its_site() -> None:
    page = measure.Link("https://example.org/a", "web.page", site="website.wordpress")
    assert measure.is_right(page, ["web.page/page", "website.wordpress/site"])
    assert not measure.is_right(page, ["web.page/page", "website/site"])
    assert not measure.is_right(page, ["website.wordpress/site", "web.page/page"])
    folder = measure.Link("https://example.org/b", "cloud.nextcloud", scope="folder")
    assert measure.is_right(folder, ["cloud.nextcloud/folder"])
    assert not measure.is_right(folder, ["cloud.nextcloud/file"])
    assert not measure.is_right(folder, [])


def test_nfr_perf_03_the_measure_passes_or_fails() -> None:
    good, wrong = result("website/site"), result("file/file")
    slow = result("website/site", seconds=11.0)
    assert measure.passes([good] * 95 + [wrong] * 5, 100)
    assert not measure.passes([good] * 94 + [wrong] * 6, 100)
    assert measure.passes([good] * 90 + [slow] * 10, 100)
    assert not measure.passes([good] * 89 + [slow] * 11, 100)
    gone = result(availability="unreachable")
    assert measure.passes([good] * 100 + [gone] * 50, 100)
    assert not measure.passes([good] * 99 + [gone] * 50, 100)


def test_a_mistake_of_maruvan_is_a_wrong_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def detect(url: str, **options: Any) -> dict[str, Any]:
        if "broken" in url:
            raise NameError("name 'x' is not defined")
        return document("website/site")

    monkeypatch.setattr(measure, "detect", detect)
    monkeypatch.setattr(measure, "PAUSE_S", 0)
    links = [measure.Link(f"https://{name}.example/", "website") for name in ("good", "broken")]
    results = asyncio.run(measure.measure(links, None))
    assert [r.right for r in results] == [True, False]
    lines = list(measure.report(results))
    assert lines[-1].startswith("WRONG   https://broken.example/: website, found NameError")
    assert not measure.passes(results, 1)


def test_the_script_writes_what_it_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def detect(url: str, **options: Any) -> dict[str, Any]:
        assert options == {"network": {"proxy": "http://127.0.0.1:1"}}
        return document("website/site")

    links = tmp_path / "links.yaml"
    links.write_text("- type: website\n  links: [https://a.example/]\n- type: file\n  links: [b]\n")
    monkeypatch.setattr(measure, "detect", detect)
    monkeypatch.setattr(measure, "PAUSE_S", 0)
    args = ["--links", str(links), "--type", "website", "--proxy", "http://127.0.0.1:1"]
    monkeypatch.setattr(sys, "argv", ["measure", *args, "--json", str(tmp_path / "out.json")])
    measure.main()
    assert "website" in capsys.readouterr().out
    [row] = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert row["right"] and row["found"] == ["website/site"]
