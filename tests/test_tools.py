"""External tool adapter and manager (FR-STR-11, FR-TOOL-01…07, ADR-0009)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel
from typer.testing import CliRunner

import maruvan_schemas
from maruvan_cli.app import app
from maruvan_core.context import JobContext
from maruvan_core.describe import describe
from maruvan_core.errors import AccessDenied, Blocked, Unavailable, UsageError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.package import PackageWriter
from maruvan_core.plugin_api import Assessment, Capability, ResourceCandidate, RunOutput
from maruvan_core.registry import StrategyEntry
from maruvan_core.runner import RunRequest, run_project
from maruvan_core.tools import (
    Tool,
    ToolBlocked,
    ToolFailed,
    ToolMissing,
    ToolSpec,
    find_tool,
    parse_version,
    strategy_tools,
    tool_environment,
    version_matches,
)
from tool_fixture import install_managed, install_tool, path_without

needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="the fake tools are scripts")

SPEC = ToolSpec(
    name="faketool",
    title="Fake tool for tests",
    versions=">=1.2,<2",
    json_progress=True,
    license="MIT",
    install_hint="pip install faketool",
)
REGISTRY = {"faketool": SPEC}


@pytest.fixture
def tool_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fake tool on ``PATH`` and an empty managed tools folder."""
    bin_dir = tmp_path / "bin"
    install_tool(bin_dir)
    monkeypatch.setenv("PATH", f"{bin_dir}:{path_without('faketool')}")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    return bin_dir


@pytest.fixture
def no_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", path_without("faketool"))
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))


def job(tmp_path: Path, **network: Any) -> tuple[JobContext, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    package = PackageWriter(tmp_path / "captures" / "cap_test")
    ctx = JobContext(
        "prj_test",
        "cap_test",
        None,  # type: ignore[arg-type]  # the adapter does not use the HTTP session
        Emitter(events.append),
        package=package,
        network=network,
    )
    return ctx, events


# --- versions and lookup -------------------------------------------------------------------


def test_version_constraints() -> None:
    assert version_matches("1.0.8", ">=1.0.8,<2")
    assert not version_matches("2.0", ">=1.0.8,<2")
    assert not version_matches("1.0.7", ">=1.0.8,<2")
    assert version_matches("1.1", "==1.1.0")
    assert version_matches("v0.6.76", ">=0.6")
    assert version_matches("1.0.8rc1", "!=1.0.7")
    assert not version_matches("unknown", ">=1")
    assert version_matches("0.1", "")
    assert parse_version("1.0.8rc1") == (1, 0, 8)
    with pytest.raises(ValueError, match="not a version constraint"):
        ToolSpec(name="bad", versions="~1")
    with pytest.raises(ValueError, match="invalid tool name"):
        ToolSpec(name="Bad Name")


@needs_posix
def test_find_tool_on_path(tool_path: Path) -> None:
    status = find_tool(SPEC)
    assert status.state == "ok", status.message
    assert status.version == "1.2.3"
    assert status.source == "path"
    assert status.executable == str(tool_path / "faketool")
    tool = status.tool()
    assert tool.software() == {"name": "faketool", "version": "1.2.3"}
    assert find_tool("faketool", registry=REGISTRY).usable


def test_missing_tool_explains_how_to_install(no_tool: None) -> None:
    status = find_tool(SPEC)
    assert status.state == "missing"
    assert status.message == "faketool is not installed: pip install faketool"
    with pytest.raises(ToolMissing) as excinfo:
        status.tool()
    assert excinfo.value.exit_code == ExitCode.NEEDS_ACCESS  # a person installs it
    assert find_tool("nope", registry=REGISTRY).state == "unknown"


@needs_posix
def test_unsupported_version(tool_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_TOOL_VERSION_LINE", "faketool version 2.5.0")
    status = find_tool(SPEC)
    assert status.state == "unsupported"
    assert status.version == "2.5.0"
    assert "needs >=1.2,<2" in status.message and "pip install faketool" in status.message


@needs_posix
def test_unknown_version_is_usable_with_a_note(tool_path: Path) -> None:
    spec = ToolSpec(name="faketool", versions=">=1.2,<2", version_args=())
    status = find_tool(spec)
    assert status.usable and status.version is None
    assert "version unknown" in status.message


@needs_posix
def test_broken_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "bin" / "faketool"
    script.parent.mkdir()
    script.write_text("#!/nonexistent/interpreter\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:{path_without('faketool')}")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    status = find_tool(SPEC)
    assert status.state == "broken"
    assert "cannot be started" in status.message


@needs_posix
def test_managed_folder_comes_first_and_version_from_metadata(
    tool_path: Path, tmp_path: Path
) -> None:
    spec = ToolSpec(name="faketool", versions=">=1.2,<2", version_args=(), distribution="FakeTool")
    root = tmp_path / "tools"
    install_managed(root, "faketool", "1.4.0", distribution="faketool")
    status = find_tool(spec)
    assert (status.source, status.version) == ("managed", "1.4.0")
    assert status.executable == str(root / "faketool" / "1.4.0" / "bin" / "faketool")

    # an unsupported newer managed version is skipped for a supported one
    install_managed(root, "faketool", "3.0.0", distribution="faketool")
    assert find_tool(spec).version == "1.4.0"


@needs_posix
def test_unsupported_managed_version_falls_back_to_path(tool_path: Path, tmp_path: Path) -> None:
    install_managed(tmp_path / "tools", "faketool", "3.0.0", distribution="faketool")
    spec = ToolSpec(name="faketool", versions=">=1.2,<2", distribution="faketool")
    status = find_tool(spec)
    assert (status.source, status.version) == ("path", "1.2.3")


@needs_posix
def test_version_from_the_egg_info_of_an_old_installation(tmp_path: Path) -> None:
    """``setup.py install`` leaves ``wparc-1.0.5-py3.13.egg-info``: it must not pass as a
    version that nobody knows."""
    root = tmp_path / "tools"
    script = install_managed(root, "faketool", "1.0.5", distribution="faketool")
    (info,) = script.parent.parent.rglob("faketool-1.0.5.dist-info")
    info.rename(info.with_name("faketool-1.0.5-py3.13.egg-info"))
    spec = ToolSpec(name="faketool", versions=">=1.2,<2", version_args=(), distribution="faketool")
    status = find_tool(spec, tools_root=root, path="")
    assert (status.state, status.version) == ("unsupported", "1.0.5")


def test_strategy_tools_reads_requires() -> None:
    class Strategy:
        requires = ("browser", "tool:wparc")
        optional_requires = ("tool:readpst", "tool:wparc")

    assert strategy_tools(Strategy) == [("wparc", True), ("readpst", False)]


# --- running -------------------------------------------------------------------------------


@needs_posix
def test_run_writes_raw_output_log_and_events(tool_path: Path, tmp_path: Path) -> None:
    ctx, events = job(tmp_path)
    tool = find_tool(SPEC).tool()
    result = asyncio.run(tool.run(["ok", "--password", "hunter2"], ctx, secrets=["hunter2"]))
    assert result.ok and result.returncode == 0
    package = ctx.require_package()
    assert (package.data / "raw" / "faketool" / "native.jsonl").read_text() == '{"id": 1}\n'

    log = (package.data / "logs" / "faketool.log").read_text("utf-8")
    assert "hunter2" not in log and str(tmp_path) not in log
    assert "$ faketool ok --password ***" in log
    assert "plain line with --password ***" in log
    assert "cwd <capture>/data/raw/faketool" in log
    assert "no newline at the end" in log  # a last line without a newline is kept
    assert "s3cr3t" not in log  # URL secrets of JSON lines are masked too
    assert log.rstrip().endswith("exit code 0")
    assert result.log == "data/logs/faketool.log"

    [progress] = [e for e in events if e["event"] == "progress"]
    assert progress["phase"] == "posts"
    assert (progress["done"], progress["total"], progress["bytes"]) == (1, 2, 10)
    assert "s3cr3t" not in progress["current"] and "<masked>" in progress["current"]
    warnings = [e["message"] for e in events if e["event"] == "warning"]
    assert warnings == ["faketool: route /wp/v2/users is closed"]
    [wait] = [e for e in events if e["event"] == "wait"]
    assert wait["seconds"] == 1.5
    assert result.finished is not None and result.finished["status"] == "complete"
    assert ctx.software == [{"name": "faketool", "version": "1.2.3"}]
    assert all("hunter2" not in json.dumps(e) for e in events)


@needs_posix
@pytest.mark.parametrize(
    ("code", "error_class", "exit_code"),
    [
        (1, ToolFailed, ExitCode.ERROR),
        (2, UsageError, ExitCode.USAGE),
        (4, AccessDenied, ExitCode.NEEDS_ACCESS),
        (7, Blocked, ExitCode.BLOCKED),
        (8, Unavailable, ExitCode.UNAVAILABLE),
        (42, ToolFailed, ExitCode.ERROR),
    ],
)
def test_fr_job_07_exit_codes_map_to_errors(
    tool_path: Path, tmp_path: Path, code: int, error_class: type, exit_code: ExitCode
) -> None:
    ctx, _ = job(tmp_path)
    result = find_tool(SPEC).tool().run_sync(["fail", str(code)], ctx)
    assert result.exit_code == exit_code
    error = result.error()
    assert isinstance(error, error_class)
    assert error.exit_code == exit_code
    assert error.tool == "faketool" and error.returncode == code
    assert f"faketool ended with exit code {code}" in str(error)
    assert "Error: something broke" in str(error)
    assert "see data/logs/faketool.log" in str(error)
    with pytest.raises(error_class):
        result.check()


@needs_posix
def test_partial_exit_code_is_not_an_error(tool_path: Path, tmp_path: Path) -> None:
    ctx, _ = job(tmp_path)
    result = find_tool(SPEC).tool().run_sync(["fail", "3"], ctx)
    assert result.partial and result.error() is None
    assert result.check() is result


@needs_posix
def test_tool_without_exit_code_contract(tool_path: Path, tmp_path: Path) -> None:
    spec = ToolSpec(name="faketool", exit_codes={0: ExitCode.OK})  # like readpst
    ctx, _ = job(tmp_path)
    result = find_tool(spec).tool().run_sync(["fail", "7"], ctx)
    assert result.exit_code == ExitCode.ERROR
    error = result.error()
    assert isinstance(error, ToolFailed) and not isinstance(error, ToolBlocked)
    assert "exit code 7:" in str(error)  # no meaning guessed for an unknown contract


@needs_posix
def test_environment_hides_credentials_and_passes_network(
    tool_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MARUVAN_CRED_WORK", "passphrase")
    ctx, _ = job(tmp_path, proxy="http://proxy.local:3128", ca_bundle="/etc/ca.pem")
    tool = find_tool(SPEC).tool()
    tool.run_sync(["env"], ctx, env={"EXTRA": "1"})
    log = (ctx.require_package().data / "logs" / "faketool.log").read_text("utf-8")
    seen = json.loads(next(line for line in log.splitlines() if line.startswith("{")))
    assert seen == {
        "HTTP_PROXY": "http://proxy.local:3128",
        "HTTPS_PROXY": "http://proxy.local:3128",
        "REQUESTS_CA_BUNDLE": "/etc/ca.pem",
        "MARUVAN_CRED_WORK": None,
        "EXTRA": "1",
    }
    assert "MARUVAN_CRED_WORK" not in tool_environment()


@needs_posix
def test_cancel_sends_sigterm(tool_path: Path, tmp_path: Path) -> None:
    ctx, _ = job(tmp_path)
    tool = find_tool(SPEC).tool()
    marker = tmp_path / "marker.txt"

    async def scenario() -> None:
        task = asyncio.ensure_future(tool.run(["sleep", str(marker)], ctx))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if marker.exists():
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert marker.read_text().split() == ["started", "terminated"]
    log = (ctx.require_package().data / "logs" / "faketool.log").read_text("utf-8")
    assert "stopping: SIGTERM" in log and "SIGKILL" not in log


@needs_posix
def test_stubborn_tool_is_killed(
    tool_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Tool, "terminate_grace", 0.3)
    ctx, _ = job(tmp_path)
    tool = find_tool(SPEC).tool()
    marker = tmp_path / "marker.txt"

    async def scenario() -> None:
        task = asyncio.ensure_future(tool.run(["stubborn", str(marker)], ctx))
        for _ in range(200):
            await asyncio.sleep(0.05)
            if marker.exists():
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    log = (ctx.require_package().data / "logs" / "faketool.log").read_text("utf-8")
    assert "stopping: SIGTERM" in log and "SIGKILL" in log


@needs_posix
@pytest.mark.parametrize("driver", ["async", "sync"])
def test_time_limit_stops_the_tool(
    tool_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: str
) -> None:
    monkeypatch.setattr(Tool, "watch_interval", 0.05)
    ctx, _ = job(tmp_path)
    tool = find_tool(SPEC).tool()
    marker = tmp_path / "marker.txt"
    with pytest.raises(ToolFailed, match="did not finish in 1 s"):
        if driver == "async":
            asyncio.run(tool.run(["sleep", str(marker)], ctx, timeout=0.6))
        else:
            tool.run_sync(["sleep", str(marker)], ctx, timeout=0.6)
    assert marker.read_text().split() == ["started", "terminated"]


@needs_posix
@pytest.mark.parametrize("driver", ["async", "sync"])
def test_growth_of_the_output_is_progress(
    tool_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, driver: str
) -> None:
    monkeypatch.setattr(Tool, "watch_interval", 0.05)
    ctx, events = job(tmp_path)
    tool = find_tool(SPEC).tool()
    raw = tool.raw_dir(ctx)
    if driver == "async":
        result = asyncio.run(tool.run(["grow", "5"], ctx, watch=raw))
    else:
        result = tool.run_sync(["grow", "5"], ctx, watch=raw)
    assert result.ok
    growth = [e for e in events if e["event"] == "progress" and e["phase"] == "faketool"]
    assert growth and growth[-1]["message"] == "files written"
    assert 1 <= growth[-1]["done"] <= 5
    assert [e["done"] for e in growth] == sorted(e["done"] for e in growth)


@needs_posix
def test_lines_go_to_a_handler_and_long_lines_are_safe(tool_path: Path, tmp_path: Path) -> None:
    ctx, _ = job(tmp_path)
    seen: list[tuple[str, int]] = []
    tool = find_tool(SPEC).tool()
    result = tool.run_sync(["long-line"], ctx, on_line=lambda s, line: seen.append((s, len(line))))
    assert result.ok
    assert ("stdout", 5) in seen  # "short"
    assert sum(length for _, length in seen) >= 3 * 1024 * 1024


# --- strategies: runner, describe, CLI -----------------------------------------------------


class FakeOptions(BaseModel):
    pass


class NeedsFakeTool:
    id: ClassVar[str] = "cms.fake.tool"
    version: ClassVar[str] = "0.1.0"
    title: ClassVar[dict[str, str]] = {"en": "Fake tool strategy"}
    description: ClassVar[dict[str, str]] = {"en": "Runs the fake tool"}
    resource_types: ClassVar[frozenset[str]] = frozenset({"website.fake"})
    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    experimental: ClassVar[bool] = False
    requires: ClassVar[tuple[str, ...]] = ("tool:faketool",)
    Options: ClassVar[type[BaseModel]] = FakeOptions

    def assess(self, candidate: ResourceCandidate) -> Assessment:
        return Assessment(applicable=True, score=0.9, requires=list(self.requires))

    async def estimate(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> dict[str, Any]:
        return {"estimate": {"requests": 1}, "warnings": []}

    async def run(
        self, ctx: JobContext, candidate: ResourceCandidate, options: BaseModel
    ) -> RunOutput:
        tool = find_tool(SPEC).tool()
        result = (await tool.run(["ok"], ctx)).check()
        return RunOutput(stats={"tool_seconds": round(result.seconds, 3)})


def write_project(tmp_path: Path) -> Path:
    project = tmp_path / "fake.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: fake\ntitle: Fake\ndescription: Test.\n'
        "target:\n  url: https://example.org/\n"
        "strategy:\n  id: cms.fake.tool\n",
        encoding="utf-8",
    )
    return project


def run_fake(tmp_path: Path, **kwargs: Any) -> Any:
    return run_project(
        RunRequest(
            path=write_project(tmp_path),
            storage_root=tmp_path / "storage",
            events=Emitter(),
            strategies={NeedsFakeTool.id: NeedsFakeTool},  # type: ignore[dict-item]
            tools=REGISTRY,
            **kwargs,
        )
    )


def test_fr_tool_07_runner_refuses_without_required_tool(tmp_path: Path, no_tool: None) -> None:
    result = run_fake(tmp_path)
    assert result.exit_code == int(ExitCode.NEEDS_ACCESS)
    assert result.message == (
        "strategy cms.fake.tool needs: faketool is not installed: pip install faketool; "
        "check with `maruvan tools status`"
    )
    assert not (tmp_path / "storage").exists()  # nothing registered, no capture

    plan = run_fake(tmp_path, dry_run=True)
    assert plan.exit_code == 0
    assert plan.plan["warnings"] == ["faketool is not installed: pip install faketool"]


@needs_posix
def test_fr_tool_05_manifest_lists_the_tool(tmp_path: Path, tool_path: Path) -> None:
    result = run_fake(tmp_path)
    assert result.exit_code == 0, result.message
    manifest = result.manifest
    assert {"name": "faketool", "version": "1.2.3"} in manifest["software"]
    roles = {a["path"]: a["role"] for a in manifest["artifacts"]}
    assert roles["data/logs/faketool.log"] == "log"
    assert roles["data/raw/faketool/native.jsonl"] == "raw"
    Draft202012Validator(maruvan_schemas.load("manifest")).validate(manifest)


def test_describe_reports_tool_availability(no_tool: None) -> None:
    entry = StrategyEntry(strategy=NeedsFakeTool, distribution=None)  # type: ignore[arg-type]
    document = describe(strategies=[entry], tools=REGISTRY)
    Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
    [strategy] = document["strategies"]
    assert strategy["available"] is False
    assert strategy["unavailable_reason"] == "faketool is not installed: pip install faketool"
    [tool] = document["tools"]
    assert tool["name"] == "faketool" and tool["state"] == "missing"
    assert tool["used_by"] == [{"strategy": "cms.fake.tool", "required": True}]


@needs_posix
def test_describe_strategy_available_with_tool(tool_path: Path) -> None:
    entry = StrategyEntry(strategy=NeedsFakeTool, distribution=None)  # type: ignore[arg-type]
    document = describe(strategies=[entry], tools=REGISTRY)
    Draft202012Validator(maruvan_schemas.load("describe")).validate(document)
    [strategy] = document["strategies"]
    assert strategy["available"] is True and "unavailable_reason" not in strategy
    assert document["tools"][0]["version"] == "1.2.3"


@needs_posix
def test_cli_tools_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "tools"
    install_managed(root, "wparc", "1.0.8", distribution="wparc")
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(root))
    monkeypatch.setenv("PATH", path_without("wparc", "ydiskarc", "readpst"))
    runner = CliRunner()

    result = runner.invoke(app, ["tools", "status", "--json"])
    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["tools_dir"] == str(root)
    tools = {item["name"]: item for item in document["tools"]}
    assert {"readpst", "wparc", "ydiskarc"} <= set(tools)
    assert (tools["wparc"]["state"], tools["wparc"]["version"]) == ("ok", "1.0.8")
    assert tools["wparc"]["source"] == "managed"
    assert tools["ydiskarc"]["state"] == "missing"
    assert tools["readpst"]["copyleft"] is True
    assert {"strategy": "import.mail", "required": False} in tools["readpst"]["used_by"]

    result = runner.invoke(app, ["tools", "status", "wparc"])
    assert result.exit_code == 0
    assert "wparc" in result.stdout and "1.0.8" in result.stdout and "managed" in result.stdout

    result = runner.invoke(app, ["tools", "status", "ydiskarc"])
    assert result.exit_code == int(ExitCode.NEEDS_ACCESS)
    assert "uv tool install ydiskarc" in result.stdout

    result = runner.invoke(app, ["tools", "status", "nope", "--json"])
    assert result.exit_code == int(ExitCode.USAGE)
    assert "unknown tool" in json.loads(result.stdout)["message"]


# --- an answer on the standard output (ADR-0062, item 12) -------------------------------------


@needs_posix
def test_the_output_goes_to_a_file_and_not_to_the_log(tmp_path: Path, tool_path: Path) -> None:
    package = PackageWriter(tmp_path / "capture")
    ctx = JobContext(
        project_id="p",
        capture_id="c",
        http=None,
        events=Emitter(),
        package=package,  # type: ignore[arg-type]
    )
    answer = tmp_path / "answer.txt"
    tool = find_tool("faketool", registry=REGISTRY).tool()
    result = asyncio.run(tool.run(["long-line"], ctx, cwd=tmp_path, output=answer))
    assert result.returncode == 0
    assert answer.stat().st_size == 3 * 1024 * 1024 + 7  # as it is, not cut into lines
    assert "yyy" not in package.path("logs/faketool.log").read_text()
    asyncio.run(tool.run(["fail", "1"], ctx, cwd=tmp_path, output=answer))
    assert "something broke" in package.path("logs/faketool.log").read_text()


@needs_posix
def test_a_dry_run_has_no_package_and_no_log(tmp_path: Path, tool_path: Path) -> None:
    ctx = JobContext(project_id="p", capture_id="c", http=None, events=Emitter())  # type: ignore[arg-type]
    tool = find_tool("faketool", registry=REGISTRY).tool()
    result = tool.run_sync(["fail", "1"], ctx, cwd=tmp_path)
    assert result.log == "" and "something broke" in result.tail[-1]
    with pytest.raises(ToolFailed) as failed:
        result.check()
    assert "see" not in str(failed.value)
