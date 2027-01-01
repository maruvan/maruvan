"""Batch detection and project creation from lists of links (FR-IMP-01, FR-DET-11, FR-PRJ-09,
FR-RUL-03)."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import maruvan_core.detect as detect_module
from http_server import serve
from maruvan_cli.app import app
from maruvan_core.detect import detect_many_sync
from maruvan_core.drafts import AmbiguousChoice, choose
from maruvan_core.errors import UsageError
from maruvan_core.linklists import read_links

runner = CliRunner()


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def cli(*args: str) -> tuple[int, Any]:
    result = runner.invoke(app, [*args, "--json"])
    stdout = result.stdout.strip()
    return result.exit_code, json.loads(stdout) if stdout else None


# --- link lists (FR-IMP-01) ---


def test_fr_imp_01_txt(tmp_path: Path) -> None:
    path = tmp_path / "links.txt"
    path.write_text(
        "# campaign 2026\n"
        "https://example.org/reports  # the reports section\n"
        "\n"
        "example.org/reports\n"
        "@durov\n"
        "https://example.org/reports?utm_source=mail\n"
        "not a link\n",
        encoding="utf-8",
    )
    links = read_links(path)
    assert [(link.url, link.line) for link in links] == [
        ("https://example.org/reports", 2),
        ("@durov", 5),
        ("not a link", 7),
    ]


def test_fr_imp_01_csv(tmp_path: Path) -> None:
    path = tmp_path / "links.csv"
    path.write_text(
        "Title;URL;Name\n"
        "Annual report;https://example.org/a.pdf;annual-2026\n"
        ";;\n"
        "News;https://news.example.org/;\n",
        encoding="utf-8-sig",
    )
    links = read_links(path)
    assert [(link.url, link.name, link.title, link.line) for link in links] == [
        ("https://example.org/a.pdf", "annual-2026", "Annual report", 2),
        ("https://news.example.org/", None, "News", 4),
    ]


def test_fr_imp_01_csv_needs_url_column(tmp_path: Path) -> None:
    path = tmp_path / "links.csv"
    path.write_text("link,title\nhttps://example.org/,x\n", encoding="utf-8")
    with pytest.raises(UsageError, match="no 'url' column"):
        read_links(path)


BOOKMARKS = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE>
<H1>Bookmarks</H1>
<DL><p>
    <DT><H3>Archive</H3>
    <DL><p>
        <DT><A HREF="https://example.org/" ADD_DATE="1700000000">Example &amp; Co</A>
        <DT><A HREF="javascript:alert(1)">Bookmarklet</A>
        <DT><A HREF="place:sort=8">Recent</A>
        <DT><A HREF="ftp://ftp.example.org/pub/">FTP</A>
        <DT><A HREF="https://example.org">Example again</A>
    </DL><p>
</DL><p>
"""


@pytest.mark.parametrize("filename", ["bookmarks.html", "bookmarks.txt"])
def test_fr_imp_01_html_bookmarks(tmp_path: Path, filename: str) -> None:
    path = tmp_path / filename
    path.write_text(BOOKMARKS, encoding="utf-8")
    links = read_links(path)
    assert [(link.url, link.title) for link in links] == [
        ("https://example.org/", "Example & Co"),
        ("ftp://ftp.example.org/pub/", "FTP"),
    ]


def test_missing_list_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="cannot read"):
        read_links(tmp_path / "nope.txt")


# --- batch detection (FR-DET-11) ---


def test_fr_det_11_detect_many_keeps_order_and_reports_errors(base_url: str) -> None:
    results = detect_many_sync([f"{base_url}/file.bin", "not a link", f"{base_url}/missing"])
    assert results[0]["candidates"][0]["resource_type"] == "file"
    assert results[1] == {"input": "not a link", "error": "not a link: 'not a link'"}
    assert results[2]["availability"] == "not_found"


def test_fr_det_11_limits_per_host_and_overall(monkeypatch: pytest.MonkeyPatch) -> None:
    active: Counter[str] = Counter()
    peak: Counter[str] = Counter()
    total = {"now": 0, "peak": 0}

    async def fake_detect(value: str, **_: Any) -> dict[str, Any]:
        host = detect_module.urlsplit(detect_module.normalize_url(value)).netloc
        active[host] += 1
        total["now"] += 1
        peak[host] = max(peak[host], active[host])
        total["peak"] = max(total["peak"], total["now"])
        await asyncio.sleep(0.01)
        active[host] -= 1
        total["now"] -= 1
        return {"en": {"input": value}}

    monkeypatch.setattr(detect_module, "_detect", fake_detect)
    values = [f"https://a.example/{i}" for i in range(6)] + [
        f"https://b{i}.example/" for i in range(6)
    ]
    results = detect_many_sync(values, concurrency=4, per_host=2, detectors=[], strategies={})
    assert [r["input"] for r in results] == values
    assert peak["a.example"] == 2
    assert total["peak"] == 4


def test_detect_from_file_cli(tmp_path: Path, base_url: str) -> None:
    path = tmp_path / "links.txt"
    path.write_text(f"{base_url}/file.bin\n", encoding="utf-8")
    code, results = cli("detect", "--from-file", str(path))
    assert code == 0
    assert isinstance(results, list) and len(results) == 1
    code, results = cli("detect", f"{base_url}/file.bin", "--from-file", str(path))
    assert code == 0 and len(results) == 2
    assert cli("detect")[0] == 2


# --- policies (FR-RUL-03) ---


def detection(*candidates: tuple[str, str, list[tuple[str, bool]]]) -> dict[str, Any]:
    return {
        "input": "https://example.org/",
        "normalized_url": "https://example.org/",
        "availability": "available",
        "candidates": [
            {
                "resource_type": kind,
                "scope": scope,
                "canonical_url": "https://example.org/",
                "strategies": [{"strategy_id": s, "recommended": r} for s, r in strategies],
            }
            for kind, scope, strategies in candidates
        ],
    }


def test_fr_rul_03_policies() -> None:
    wordpress = detection(
        ("website.wordpress", "site", [("cms.wordpress.api", True), ("web.site.http", False)])
    )
    with pytest.raises(AmbiguousChoice) as error:
        choose(wordpress)
    assert error.value.candidate["resource_type"] == "website.wordpress"
    with pytest.raises(AmbiguousChoice):
        choose(wordpress, policy="ask")
    assert choose(wordpress, policy="recommended").strategy_id == "cms.wordpress.api"
    assert choose(wordpress, policy="warc-only").strategy_id == "web.site.http"

    file = detection(("file", "file", [("file.http", True)]))
    choice = choose(file, policy="warc-only")
    assert (choice.strategy_id, choice.options) == ("file.http", {"payload_policy": "warc-only"})

    channel = detection(("telegram.channel", "channel", [("telegram.channel.preview", True)]))
    with pytest.raises(UsageError, match="warc-only"):
        choose(channel, policy="warc-only")


# --- project new --from-file (FR-PRJ-09) ---


def test_fr_prj_09_create_run_and_verify(tmp_path: Path, base_url: str) -> None:
    """End to end: a list of links, one project per link, `run DIR`, `verify --all`."""
    links = tmp_path / "links.csv"
    links.write_text(
        "url,name,title\n"
        f"{base_url}/file.bin,,\n"
        f"{base_url}/redirect,,\n"
        f"{base_url}/file.bin?utm_source=x,,\n"
        f"{base_url}/file.bin?copy=1,annual-report,Annual report\n",
        encoding="utf-8",
    )
    out = tmp_path / "projects"
    code, report = cli("project", "new", "--from-file", str(links), "-o", str(out))
    assert code == 0, report
    assert report["ambiguous"] == [] and report["failed"] == []
    assert [Path(item["path"]).name for item in report["created"]] == [
        "file-bin.yaml",
        "file-bin-2.yaml",
        "annual-report.yaml",
    ]
    assert all(
        item["strategy"] == "file.http" and not item["problems"] for item in report["created"]
    )
    assert "title: Annual report" in (out / "annual-report.yaml").read_text(encoding="utf-8")

    storage = str(tmp_path / "storage")
    code, runs = cli("run", str(out), "--storage", storage)
    assert code == 0, runs
    assert len(runs["runs"]) == 3
    code, verified = cli("verify", "--all", "--storage", storage)
    assert code == 0 and len(verified["captures"]) == 3


def test_fr_rul_03_ambiguous_links_get_no_file(tmp_path: Path, base_url: str) -> None:
    links = tmp_path / "links.txt"
    links.write_text(f"{base_url}/file.bin\n{base_url}/site/\n", encoding="utf-8")
    out = tmp_path / "projects"
    for policy in ([], ["--policy", "ask"]):
        code, report = cli(
            "project", "new", "--from-file", str(links), "-o", str(out), "--force", *policy
        )
        assert code == 2
        assert [item["strategy"] for item in report["created"]] == ["file.http"]
        [ambiguous] = report["ambiguous"]
        assert ambiguous["line"] == 2
        assert "several strategies" in ambiguous["message"]
        assert ambiguous["candidates"][0]["strategies"]
    assert sorted(p.name for p in out.iterdir()) == ["file-bin.yaml"]

    code, report = cli(
        "project",
        "new",
        "--from-file",
        str(links),
        "-o",
        str(out),
        "--force",
        "--policy",
        "warc-only",
    )
    assert code == 0, report
    by_input = {item["input"]: item for item in report["created"]}
    assert by_input[f"{base_url}/site/"]["strategy"].startswith("web.")
    file_project = Path(by_input[f"{base_url}/file.bin"]["path"]).read_text(encoding="utf-8")
    assert "payload_policy: warc-only" in file_project


def test_failed_links_and_existing_files(tmp_path: Path, base_url: str) -> None:
    links = tmp_path / "links.txt"
    links.write_text(f"{base_url}/file.bin\nnot a link\n{base_url}/missing\n", encoding="utf-8")
    out = tmp_path / "projects"
    code, report = cli("project", "new", "--from-file", str(links), "-o", str(out))
    failed = {item["input"]: item for item in report["failed"]}
    assert failed["not a link"]["exit_code"] == 2
    assert failed[f"{base_url}/missing"]["exit_code"] == 8
    assert code == 1  # different failures
    assert len(report["created"]) == 1

    links.write_text(f"{base_url}/file.bin\n", encoding="utf-8")
    code, report = cli("project", "new", "--from-file", str(links), "-o", str(out))
    assert code == 6
    assert "use --force" in report["failed"][0]["error"]
    code, report = cli("project", "new", "--from-file", str(links), "-o", str(out), "--force")
    assert code == 0 and len(report["created"]) == 1


@pytest.mark.parametrize(
    "args",
    [
        ["--from-file", "links.txt"],
        ["https://example.org/", "--from-file", "links.txt", "-o", "out"],
        ["--from-file", "links.txt", "-o", "out", "--strategy", "file.http"],
        ["--from-file", "links.txt", "-o", "out", "--policy", "sometimes"],
        [],
    ],
)
def test_from_file_usage_errors(tmp_path: Path, args: list[str]) -> None:
    (tmp_path / "links.txt").write_text("https://example.org/\n", encoding="utf-8")
    resolved = [str(tmp_path / a) if a in ("links.txt", "out") else a for a in args]
    result = runner.invoke(app, ["project", "new", *resolved])
    assert result.exit_code == 2, result.output
    assert not (tmp_path / "out").exists()


def test_human_output(tmp_path: Path, base_url: str) -> None:
    links = tmp_path / "links.txt"
    links.write_text(f"{base_url}/file.bin\n{base_url}/site/\n", encoding="utf-8")
    result = runner.invoke(
        app, ["project", "new", "--from-file", str(links), "-o", str(tmp_path / "out")]
    )
    assert result.exit_code == 2
    assert "written: " in result.stdout
    assert f"{links}:2: choose: several strategies" in result.stderr
    assert "1 created, 1 need a choice, 0 failed" in result.stderr
