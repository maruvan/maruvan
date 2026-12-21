"""Detection on the network of the capture, redirects and merged candidates.

FR-DET-17: proxy, User-Agent and per-host rate of the capture; FR-DET-18: the address a
link leads to is matched again; FR-DET-19: one candidate keeps the evidence of all.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from jsonschema import Draft202012Validator
from ruamel.yaml import YAML
from typer.testing import CliRunner

import maruvan_cli.app as cli
import maruvan_core.runner as runner
import maruvan_schemas
from http_server import serve
from maruvan_core.detect import (
    PROXY_FAILED_HINT,
    HostPacer,
    ProbeContext,
    detect_many_sync,
    detect_sync,
    make_candidate,
)
from maruvan_core.drafts import PROXY_PASSWORD_NOTE, choose, draft_project
from maruvan_core.events import Emitter
from maruvan_core.http import HttpSession
from maruvan_core.plugin_api import ResourceCandidate
from maruvan_core.project import parse_project_text, validate_project
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, run_project
from socks_server import serve_socks5

FIXTURES = Path(__file__).parent / "fixtures"

TG_HTML = """<html><head><meta property="og:title" content="Example Channel"></head>
<body><div class="tgme_page_extra">12 345 subscribers</div></body></html>"""
TG_PREVIEW = '<div class="tgme_widget_message" data-post="example/121"></div>'


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def check_schema(result: dict[str, Any]) -> None:
    Draft202012Validator(maruvan_schemas.load("detection")).validate(result)


def server_address(base_url: str) -> tuple[str, int]:
    return ("127.0.0.1", int(base_url.rsplit(":", 1)[1]))


def test_fr_det_17_detect_goes_through_the_proxy(base_url: str) -> None:
    with serve_socks5() as (proxy, targets):
        result = CliRunner().invoke(
            cli.app, ["detect", f"{base_url}/file.bin", "--proxy", proxy, "--json"]
        )
        assert result.exit_code == 0, result.output
        document = json.loads(result.stdout)
        assert server_address(base_url) in targets
        text = CliRunner().invoke(cli.app, ["detect", f"{base_url}/file.bin", "--proxy", proxy])
    check_schema(document)
    assert document["proxy"] == "configured"  # the URL itself may hold a password
    assert [c["resource_type"] for c in document["candidates"]] == ["file"]
    assert "detected through the proxy" in text.stdout


def test_fr_det_17_detect_refuses_what_is_not_a_proxy() -> None:
    result = CliRunner().invoke(
        cli.app, ["detect", "https://example.org/", "--proxy", "ftp://proxy.example", "--json"]
    )
    assert result.exit_code == 2
    assert "not a proxy URL" in json.loads(result.stdout)["message"]


def test_fr_det_17_project_new_keeps_the_proxy(tmp_path: Path, base_url: str) -> None:
    output = tmp_path / "file" / "project.yaml"
    with serve_socks5() as (proxy, targets):
        result = CliRunner().invoke(
            cli.app,
            ["project", "new", f"{base_url}/file.bin", "--proxy", proxy, "-o", str(output)],
        )
        assert server_address(base_url) in targets
    assert result.exit_code == 0, result.output
    data = YAML(typ="safe").load(output.read_text(encoding="utf-8"))
    assert data["network"] == {"proxy": proxy}
    assert data["strategy"]["id"] == "file.http"


def test_fr_det_17_a_proxy_password_never_goes_into_a_project() -> None:
    detection = json.loads((FIXTURES / "detection-example.json").read_text(encoding="utf-8"))
    choice = choose(detection, policy="recommended")
    text = draft_project(detection, choice, proxy="http://user:s3cret@proxy.example:3128")
    assert "s3cret" not in text and "user" not in text
    project = parse_project_text(text)
    assert project.data["network"]["proxy"] == "${MARUVAN_PROXY}"
    assert "set MARUVAN_PROXY to the proxy URL" in text  # the comment says what to do
    strategies = {entry.strategy.id: entry.strategy for entry in discover_strategies()}
    assert not [p for p in validate_project(project, strategies) if p.severity == "error"]
    plain = draft_project(detection, choice, proxy="socks5://127.0.0.1:1080")
    assert parse_project_text(plain).data["network"]["proxy"] == "socks5://127.0.0.1:1080"


def test_fr_det_17_project_new_says_where_the_proxy_password_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    detection = json.loads((FIXTURES / "detection-example.json").read_text(encoding="utf-8"))
    seen: dict[str, Any] = {}

    def fake(url: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return detection

    monkeypatch.setattr(cli, "detect_sync", fake)
    output = tmp_path / "project.yaml"
    result = CliRunner().invoke(
        cli.app,
        [
            "project",
            "new",
            detection["input"],
            "--policy",
            "recommended",
            "--proxy",
            "http://user:s3cret@proxy.example:3128",
            "-o",
            str(output),
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["network"] == {"proxy": "http://user:s3cret@proxy.example:3128"}
    assert PROXY_PASSWORD_NOTE in result.stderr
    assert "s3cret" not in output.read_text(encoding="utf-8")


def test_fr_det_17_run_detects_with_the_network_of_the_project(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project without a strategy is detected through its proxy, with its User-Agent."""
    seen: dict[str, Any] = {}
    real = runner.detect

    async def spy(url: str, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return await real(url, **kwargs)

    monkeypatch.setattr(runner, "detect", spy)
    path = tmp_path / "auto.yaml"
    with serve_socks5() as (proxy, targets):
        path.write_text(
            'maruvan: "1.0"\nkind: project\nname: auto\ntitle: Auto\ndescription: A file\n'
            f"target:\n  url: {base_url}/file.bin\n"
            f"network:\n  proxy: {proxy}\n  user_agent: Archivist/1.0\n  per_host_rps: 1000\n",
            encoding="utf-8",
        )
        result = run_project(
            RunRequest(
                path=path,
                storage_root=tmp_path / "storage",
                events=Emitter(None),
                http_backoff=0.0,
                http_retries=0,
            )
        )
        assert server_address(base_url) in targets
    assert result.exit_code == 0, result.message
    assert result.manifest is not None and result.manifest["strategy"]["id"] == "file.http"
    assert seen["network"]["proxy"] == proxy
    assert seen["network"]["user_agent"] == "Archivist/1.0"


def test_fr_det_17_requests_to_a_host_keep_its_rate() -> None:
    pacer = HostPacer(2.0, burst=2)
    now = time.monotonic()
    waits = [pacer.reserve("example.org", now + 60) for _ in range(4)]
    assert waits[0] == pytest.approx(0, abs=0.05)
    assert waits[1] == pytest.approx(0, abs=0.05)
    assert waits[2] == pytest.approx(0.5, abs=0.05)
    assert waits[3] == pytest.approx(1.0, abs=0.05)
    # a turn after the time of the detection is not booked
    assert pacer.reserve("example.org", time.monotonic() + 0.5) is None
    assert pacer.reserve("other.example", time.monotonic() + 0.5) == pytest.approx(0, abs=0.05)
    pacer.hold("example.org", 30)
    assert pacer.busy_until("example.org") > time.monotonic() + 29
    assert pacer.busy_until("other.example") == 0


def test_fr_det_17_probes_wait_for_their_turn() -> None:
    calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(time.monotonic())
        return httpx.Response(200, text="ok")

    async def probe() -> None:
        session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
        ctx = ProbeContext(session, pacer=HostPacer(10.0, burst=1))
        async with session:
            for number in range(3):
                await ctx.get(f"https://example.org/{number}")

    asyncio.run(probe())
    assert calls[2] - calls[0] >= 0.18  # 10 a second after a burst of one


def test_fr_det_17_a_host_that_asks_to_wait_is_not_asked_again(base_url: str) -> None:
    """429 with Retry-After: 60 is not retried within detection, nor asked by the next link."""
    started = time.monotonic()
    busy, after = detect_many_sync(
        [f"{base_url}/js/busy", f"{base_url}/js/plain"], concurrency=1, per_host=1
    )
    assert time.monotonic() - started < 10
    assert busy["availability"] == "blocked"
    assert after["availability"] == "blocked" and after["candidates"] == []


def test_fr_det_17_text_output_after_a_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(values: list[str], **_: object) -> list[dict[str, object]]:
        return [
            {
                "input": values[0],
                "normalized_url": values[0],
                "final_url": None,
                "availability": "blocked",
                "proxy": "configured",
                "candidates": [],
            }
        ]

    monkeypatch.setattr(cli, "detect_many_sync", fake)
    result = CliRunner().invoke(
        cli.app, ["detect", "https://example.org/", "--proxy", "socks5://127.0.0.1:1080"]
    )
    assert PROXY_FAILED_HINT in result.stdout
    assert "try again through a proxy" not in result.stdout


def test_fr_det_18_a_short_link_is_matched_where_it_leads() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "sho.rt":
            return httpx.Response(301, headers={"location": "https://t.me/example"})
        if request.url.path.startswith("/s/"):
            return httpx.Response(200, text=TG_PREVIEW, headers={"content-type": "text/html"})
        return httpx.Response(200, text=TG_HTML, headers={"content-type": "text/html"})

    session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
    result = detect_sync("https://sho.rt/abc", http=session)
    check_schema(result)
    assert result["final_url"] == "https://t.me/example"
    # a Telegram link after the redirect: no website candidates for t.me
    assert [c["resource_type"] for c in result["candidates"]] == ["telegram.channel"]
    channel = result["candidates"][0]
    assert "the link leads to https://t.me/example" in channel["evidence"]
    assert channel["title"] == "Example Channel"
    assert calls.count("https://t.me/example") == 1  # the redirect answered it already


def test_fr_det_18_text_output_shows_where_a_link_leads(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(values: list[str], **_: object) -> list[dict[str, object]]:
        return [
            {
                "input": values[0],
                "normalized_url": "https://sho.rt/abc",
                "final_url": "https://t.me/example",
                "availability": "redirected",
                "candidates": [],
            }
        ]

    monkeypatch.setattr(cli, "detect_many_sync", fake)
    result = CliRunner().invoke(cli.app, ["detect", "https://sho.rt/abc"])
    assert "leads to https://t.me/example" in result.stdout


class _Pages:
    id: ClassVar[str] = "pages"
    priority: ClassVar[int] = 10
    generic: ClassVar[bool] = False

    def match_url(self, url: str) -> float:
        return 0.5

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        return [
            make_candidate(
                "website",
                "site",
                "https://example.org/",
                confidence=0.5,
                evidence=["HTML page", "meta generator: Hugo"],
                estimate={"pages": None},
                attributes={"generator": "Hugo"},
            )
        ]


class _Sitemap(_Pages):
    id: ClassVar[str] = "sitemap"

    def match_url(self, url: str) -> float:
        return 0.6

    async def probe(self, url: str, ctx: ProbeContext) -> list[ResourceCandidate]:
        return [
            make_candidate(
                "website",
                "site",
                "https://example.org/",
                confidence=0.9,
                title="Example",
                evidence=["sitemap.xml", "HTML page"],
                estimate={"pages": 12},
                attributes={"sitemap": "https://example.org/sitemap.xml"},
            )
        ]


def test_fr_det_19_the_same_candidate_keeps_all_evidence() -> None:
    session = HttpSession(
        user_agent="test",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html></html>")),
        retries=0,
    )
    result = detect_sync(
        "https://example.org/", detectors=[_Pages, _Sitemap], strategies={}, http=session
    )
    check_schema(result)
    assert len(result["candidates"]) == 1
    merged = result["candidates"][0]
    assert merged["confidence"] == 0.9
    assert merged["evidence"] == ["sitemap.xml", "HTML page", "meta generator: Hugo"]
    assert merged["title"] == "Example"
    assert merged["estimate"] == {"pages": 12}
    assert merged["attributes"] == {
        "generator": "Hugo",
        "sitemap": "https://example.org/sitemap.xml",
    }
