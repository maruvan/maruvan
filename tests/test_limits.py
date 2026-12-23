"""The limits section of a project for every strategy; a capture stopped by one waits for the
user (FR-JOB-16)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from http_server import serve
from maruvan_cli.app import app
from maruvan_core.catalog import Catalog, get_job, list_jobs, request_cancel, request_resume
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter
from maruvan_core.limits import apply_limits, limit_value, raise_limit, skipped_limits
from maruvan_core.project import parse_project_text, validate_project
from maruvan_core.registry import discover_strategies
from maruvan_core.runner import RunRequest, run_project

STRATEGIES = {entry.strategy.id: entry.strategy for entry in discover_strategies()}


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


def options_of(strategy_id: str, given: dict[str, Any] | None = None) -> Any:
    cls = STRATEGIES[strategy_id]
    return cls.Options, cls.Options.model_validate(given or {})


def test_fr_job_16_limits_become_options_of_the_strategy() -> None:
    model, defaults = options_of("web.site.http")
    applied = apply_limits(
        model, defaults, {"max_items": 50_000, "max_bytes": "1GB", "max_duration": "2w"}
    )
    # a limit replaces the default of the option, even a larger one
    assert applied.options.max_pages == 50_000
    assert int(applied.options.max_bytes) == 1_000_000_000
    assert applied.options.max_duration == "14d"  # strategies take s, m, h and d
    assert applied.applied == {
        "max_items": "max_pages",
        "max_bytes": "max_bytes",
        "max_duration": "max_duration",
    }

    _, strict = options_of("web.site.http", {"max_pages": 10, "max_duration": "48h"})
    both = apply_limits(model, strict, {"max_items": 100, "max_duration": "1d"})
    assert both.options.max_pages == 10  # strategy.options is stricter: it stays
    assert both.options.max_duration == "1d"  # the limit is stricter: it applies

    ftp_model, ftp = options_of("storage.ftp")
    on_ftp = apply_limits(ftp_model, ftp, {"max_items": 5, "max_bytes": "10MB"})
    assert on_ftp.options.max_files == 5 and int(on_ftp.options.max_total_bytes) == 10_000_000
    assert on_ftp.skipped == ()

    mail_model, mail = options_of("import.mail")
    offline = apply_limits(mail_model, mail, {"max_items": 5})
    assert offline.skipped == ("max_items",) and offline.options == mail
    assert skipped_limits(mail_model, {"max_items": 5, "max_bytes": None}) == ["max_items"]

    telegram_model, telegram = options_of("telegram.channel.preview")
    assert apply_limits(telegram_model, telegram, {"max_items": 7}).options.max_messages == 7
    with pytest.raises(UsageError, match=r"cannot be the max_pages of strategy web\.site\.http"):
        apply_limits(model, defaults, {"max_items": 0}, "web.site.http")


def test_fr_job_16_validation_names_limits_a_strategy_cannot_take() -> None:
    text = (
        'maruvan: "1.1"\nkind: project\nname: mail\ntitle: Mail\ndescription: Boxes.\n'
        "target:\n  path: boxes\n  type: mailbox\nstrategy:\n  id: import.mail\n"
        "limits:\n  max_items: 100\n"
    )
    [problem] = validate_project(parse_project_text(text), STRATEGIES)
    assert problem.severity == "warning" and problem.path == "limits.max_items"
    assert "does not apply to strategy import.mail" in problem.message


def test_fr_job_16_a_limit_is_raised_in_the_text_of_a_project() -> None:
    model, _ = options_of("web.site.http")
    text = (
        'maruvan: "1.0"  # the format\nkind: project\nname: site\ntitle: Site\n'
        "description: A site.\ntarget:\n  url: https://example.org/\n"
        "strategy:\n  id: web.site.http\n  options:\n    exclude:\n      - /tag/  # noise\n"
        "limits:\n  max_items: 100\n  max_bytes: 1GB\n"
    )
    raised = raise_limit(text, model, "max_pages", 500)
    data = parse_project_text(raised).data
    assert limit_value(model, data, "max_pages") == 500 and data["limits"]["max_items"] == 500
    assert data["strategy"]["options"] == {
        "exclude": ["/tag/"],
        "max_pages": 500,
        "continue_partial": True,
    }
    assert "# the format" in raised and "- /tag/  # noise" in raised

    bigger = parse_project_text(raise_limit(text, model, "max_bytes", "2GB")).data
    assert limit_value(model, bigger, "max_bytes") == 2_000_000_000
    assert validate_project(parse_project_text(raise_limit(text, model, "max_bytes", 3 * 10**9)),
                            STRATEGIES) == []  # fmt: skip
    longer = parse_project_text(raise_limit(text, model, "max_duration", "2d")).data
    assert (
        limit_value(model, longer, "max_duration") == "2d"
        and "max_duration" not in longer["limits"]
    )
    as_json = raise_limit(json.dumps(data), model, "max_pages", 501)
    assert json.loads(as_json)["strategy"]["options"]["max_pages"] == 501

    for option, value, message in (
        ("max_pages", 100, "is 100 now: the new limit must be higher"),
        ("max_pages", "many", "cannot be 'many'"),
        ("max_duration", "6h", "is 12h now"),
        ("max_depth", 5, "is not a limit"),
        ("max_messages", 5, "is not a limit"),
    ):
        with pytest.raises(UsageError, match=message):
            raise_limit(text, model, option, value)


def site_project(tmp_path: Path, url: str, limits: str) -> Path:
    path = tmp_path / "site.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: test-site\ntitle: Test site\n'
        f"description: Crawl test.\ntarget:\n  url: {url}\n"
        "network:\n  per_host_rps: 1000\n  per_host_connections: 4\n"
        "strategy:\n  id: web.site.http\n  options:\n    concurrency: 1\n"
        f"limits:\n{limits}",
        encoding="utf-8",
    )
    return path


def test_fr_job_16_a_capture_stopped_by_a_limit_waits_for_the_user(
    tmp_path: Path, base_url: str
) -> None:
    storage = tmp_path / "storage"
    path = site_project(tmp_path, f"{base_url}/site/", "  max_items: 2\n")
    plan = run_project(
        RunRequest(path=path, storage_root=storage, events=Emitter(None), dry_run=True)
    ).plan
    assert plan is not None and plan["limits"]["max_pages"] == 2

    events: list[dict[str, Any]] = []
    result = run_project(RunRequest(path=path, storage_root=storage, events=Emitter(events.append)))
    assert result.exit_code == 3, result.message
    assert result.manifest is not None
    assert result.manifest["coverage"]["stopped_by"] == "max_pages"
    assert result.stopped_by_limit == {"option": "max_pages", "value": 2}
    assert result.to_dict()["stopped_by_limit"] == {"option": "max_pages", "value": 2}
    assert [e["state"] for e in events if e["event"] == "state" and e["state"] != "running"] == [
        "awaiting_input"
    ]

    with Catalog.open(storage) as catalog:
        (job,) = list_jobs(catalog)
        assert job["state"] == "awaiting_input" and job["exit_code"] == 3
        assert "stopped at the limit max_pages=2" in job["message"]
        assert f"maruvan jobs resume {job['job_id']}" in job["message"]
        resumed = request_resume(catalog, job["job_id"], storage)
        assert resumed["state"] == "queued" and resumed["origin"] == "queue"

    listed = CliRunner().invoke(
        app, ["jobs", "list", "--state", "queued", "--json", "--storage", str(storage)]
    )
    assert [j["job_id"] for j in json.loads(listed.stdout)["jobs"]] == [job["job_id"]]


def test_fr_job_16_a_waiting_job_can_be_cancelled(tmp_path: Path, base_url: str) -> None:
    storage = tmp_path / "storage"
    path = site_project(tmp_path, f"{base_url}/site/", "  max_items: 1\n")
    assert run_project(RunRequest(path=path, storage_root=storage)).exit_code == 3
    with Catalog.open(storage) as catalog:
        (job,) = list_jobs(catalog)
        assert job["state"] == "awaiting_input"
        cancelled = request_cancel(catalog, job["job_id"])
        assert cancelled["state"] == "cancelled"
        assert get_job(catalog, job["job_id"])["message"] == "cancelled while awaiting_input"
