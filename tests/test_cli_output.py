"""Human output of `maruvan run`: progress, verbosity flags, storage path, unexpected errors."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import _summary, app
from maruvan_cli.console import DEBUG, NORMAL, QUIET, VERBOSE, Console, human_bytes
from maruvan_core.http import describe_error
from maruvan_core.storage import Storage
from maruvan_strategies import web_site_http

FAST = "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n"


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def write_project(tmp_path: Path, url: str) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: cli-site\ntitle: CLI site\n'
        f"description: Output test.\ntarget:\n  url: {url}/site/\n{FAST}"
        "strategy:\n  id: web.site.http\n  options:\n    max_query_variants: 2\n",
        encoding="utf-8",
    )
    return path


def invoke(*args: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(app, list(args))
    return result.exit_code, result.stdout, result.stderr


def test_run_prints_milestones_progress_and_summary(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "storage"
    code, out, err = invoke("run", str(project), "--storage", str(storage))
    assert code == 0, err
    project_dir = Storage(storage).project_dir("default", "cli-site")
    # where the files go is visible before the crawl starts
    assert f"project cli-site: {project_dir}" in err
    assert "capture cap_" in err and ".partial" in err
    assert "strategy web.site.http" in err
    assert "crawling " in err and "limits: 10000 pages" in err
    assert "sitemaps: " in err
    assert "] crawl: " in err  # at least one progress line
    assert "complete: " in err and " pages" in err
    # per-URL lines only with -v
    assert "200 page " not in err
    assert out.startswith("saved: ") and str(project_dir) in out


def test_verbose_shows_every_url(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    code, _, err = invoke("run", str(project), "--storage", str(tmp_path / "s"), "-v")
    assert code == 0, err
    assert f"200 page {base_url}/site/ (" in err
    assert "200 requisite " in err


def test_global_flags_before_the_command(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    code, _, err = invoke("--verbose", "run", str(project), "--storage", str(tmp_path / "s"))
    assert code == 0, err
    assert "200 page " in err


def test_quiet_prints_only_the_result(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    code, out, err = invoke("run", str(project), "--storage", str(tmp_path / "s"), "-q")
    assert code == 0, err
    assert err == ""
    assert out.startswith("saved: ")


def test_json_keeps_stderr_clean_and_reports_project_dir(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "s"
    code, out, err = invoke("run", str(project), "--storage", str(storage), "--json")
    assert code == 0, err
    assert err == ""
    report = json.loads(out)
    assert report["project_dir"] == str(Storage(storage).project_dir("default", "cli-site"))
    assert report["capture"].startswith(report["project_dir"])


def test_progress_json_with_json_output(tmp_path: Path, base_url: str) -> None:
    project = write_project(tmp_path, base_url)
    code, out, err = invoke(
        "run", str(project), "--storage", str(tmp_path / "s"), "--json", "--progress", "json"
    )
    assert code == 0, err
    events = [json.loads(line) for line in err.splitlines()]
    assert {"log", "progress", "state", "finished"} <= {e["event"] for e in events}
    assert json.loads(out)["exit_code"] == 0


def test_unexpected_error_is_short_and_keeps_the_partial_capture(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(web_site_http.Crawl, "run", broken)
    project = write_project(tmp_path, base_url)
    storage = tmp_path / "s"
    code, _, err = invoke("run", str(project), "--storage", str(storage))
    assert code == 1
    assert "error: unexpected error: RuntimeError: boom" in err
    assert "--debug" in err and "Traceback" not in err
    # a resumable strategy keeps what it saved: the next run continues it
    assert "partial capture kept: " in err
    captures = Storage(storage).project_dir("default", "cli-site") / "captures"
    assert len(list(captures.glob("*.partial"))) == 1

    code, _, err = invoke("run", str(project), "--storage", str(storage), "--debug")
    assert code == 1
    assert "Traceback" in err and "RuntimeError: boom" in err


def test_one_broken_page_does_not_stop_the_crawl(
    tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = web_site_http.parse_html

    def flaky_parse(text: str, url: str) -> object:
        if url.endswith("/site/page1"):
            raise ValueError("cannot parse")
        return original(text, url)

    monkeypatch.setattr(web_site_http, "parse_html", flaky_parse)
    project = write_project(tmp_path, base_url)
    code, out, err = invoke("run", str(project), "--storage", str(tmp_path / "s"), "--json")
    assert code == 0, err
    report = json.loads(out)
    assert report["manifest"]["stats"]["errors"] >= 1
    assert report["manifest"]["stats"]["pages"] > 1


def test_describe_error_names_empty_exceptions() -> None:
    assert describe_error(httpx.ReadTimeout("")) == "ReadTimeout"
    assert describe_error(ValueError("bad")) == "ValueError: bad"


def test_console_levels() -> None:
    def lines(verbosity: int) -> list[str]:
        stream = io.StringIO()
        console = Console(stream, verbosity=verbosity, tty=False)
        for event in (
            {"event": "log", "level": "info", "message": "milestone"},
            {"event": "log", "level": "debug", "message": "detail"},
            {"event": "warning", "message": "careful"},
            {"event": "wait", "seconds": 1.0, "message": "short pause"},
            {"event": "wait", "seconds": 30.0, "message": "long pause"},
            {"event": "error", "message": "broken"},
            {"event": "state", "state": "running"},
        ):
            console(event)
        return stream.getvalue().splitlines()

    assert lines(QUIET) == ["error: broken"]
    assert lines(NORMAL) == [
        "milestone",
        "warning: careful",
        "waiting 30 s: long pause",
        "error: broken",
    ]
    assert "detail" in lines(VERBOSE) and "waiting 1 s: short pause" in lines(VERBOSE)
    assert "state: running" in lines(DEBUG) and "state: running" not in lines(VERBOSE)


def test_console_progress_is_throttled_and_redrawn_on_a_terminal() -> None:
    now = [0.0]
    stream = io.StringIO()
    console = Console(stream, tty=True, interval=1.0, clock=lambda: now[0])
    event = {"event": "progress", "phase": "crawl", "done": 1, "bytes": 2048, "current": "u1"}
    console(event)
    console({**event, "done": 2, "current": "u2"})  # within the interval: skipped
    now[0] = 65.0
    console({**event, "done": 3, "current": "u3"})
    console({"event": "warning", "message": "w"})
    console.close()
    text = stream.getvalue()
    assert "[0s] crawl: 1 pages, 2.0 KB — u1" in text
    assert "u2" not in text
    assert "[1m05s] crawl: 3 pages" in text
    # the warning is printed above the progress line, which is drawn again
    assert text.index("warning: w\n") < text.rindex("u3")
    assert text.endswith("\r\x1b[K")


def test_summary_names_the_entities_in_the_right_number() -> None:
    def line(**entities: int) -> str:
        return _summary({"status": "complete", "stats": {"entities": entities}}, 2)

    assert line(media=1, taxonomy=1, post=1) == "complete: 1 media, 1 taxonomy, 1 post in 2s"
    assert line(media=2, taxonomy=2, post=3) == "complete: 2 media, 2 taxonomies, 3 posts in 2s"


def test_human_bytes() -> None:
    assert human_bytes(512) == "512 B"
    assert human_bytes(52_423_135) == "52.4 MB"
