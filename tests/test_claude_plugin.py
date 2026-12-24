"""The Claude Code plugin of Maruvan (FR-AGT-30, AC-20, ADR-0029).

The plugin bundles the agent skill, the MCP server and three commands. These checks run
without a network and without Claude Code; `claude plugin validate` runs only when the
`claude` command is installed.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import anyio
import pytest
from mcp import Client
from ruamel.yaml import YAML
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_cli.mcp.server import ServerConfig, build_server
from maruvan_core import __version__

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "integrations" / "agent" / "plugin"
PREFIX = "mcp__plugin_maruvan_maruvan__"
COMMANDS = ("archive", "archive-status", "archive-search")
READ_ONLY_COMMANDS = ("archive-status", "archive-search")
NEVER_PREALLOWED = {"cancel_job", "export_capture"}


def load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def skill(name: str) -> tuple[dict[str, Any], str]:
    text = (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.DOTALL)
    assert match, name
    return YAML(typ="safe").load(match.group(1)), match.group(2)


def sync_script() -> ModuleType:
    path = ROOT / "scripts" / "sync_plugin_skill.py"
    spec = importlib.util.spec_from_file_location("sync_plugin_skill", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def server_tools(tmp_path: Path) -> dict[str, bool]:
    """Tool names of the MCP server with their read-only hint."""

    async def scenario() -> dict[str, bool]:
        server = build_server(ServerConfig(storage_root=tmp_path / "storage"))
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
        return {t.name: bool(t.annotations and t.annotations.read_only_hint) for t in tools}

    return anyio.run(scenario)


def test_fr_agt_30_manifest() -> None:
    manifest = load_json(PLUGIN / ".claude-plugin" / "plugin.json")
    assert manifest["name"] == "maruvan"
    assert manifest["license"] == "MIT OR Apache-2.0"
    assert manifest["description"] and manifest["repository"]
    assert (PLUGIN / "README.md").is_file()


def test_fr_agt_30_mcp_server_is_maruvan_mcp() -> None:
    """The server asks the user before every capture: /maruvan:archive pre-allows
    run_project, so the approval of that call must never count as the user's yes."""
    servers = load_json(PLUGIN / ".mcp.json")["mcpServers"]
    assert servers == {"maruvan": {"command": "maruvan", "args": ["mcp", "--require-elicitation"]}}
    help_text = CliRunner().invoke(app, ["mcp", "--help"]).output
    assert "--require-elicitation" in help_text


def test_marketplace_lists_the_plugin() -> None:
    marketplace = load_json(ROOT / ".claude-plugin" / "marketplace.json")
    (entry,) = marketplace["plugins"]
    assert entry["name"] == "maruvan"
    source = entry["source"]
    assert source["source"] == "git-subdir"
    assert source["url"] == "https://github.com/maruvan/maruvan.git"
    assert (ROOT / source["path"]).resolve() == PLUGIN


def test_marketplace_serves_the_last_release() -> None:
    """The plugin of `main` may name commands that PyPI does not have yet (ADR-0029)."""
    (entry,) = load_json(ROOT / ".claude-plugin" / "marketplace.json")["plugins"]
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\] - ", changelog, re.MULTILINE)
    # the pull request of a release dates its version before the tag exists
    served = released[1] if __version__ == released[0] else released[0]
    assert entry["source"]["ref"] == f"v{served}"


def test_skill_copy_skips_files_git_ignores(tmp_path: Path) -> None:
    """.DS_Store or __pycache__ in the skill or its copy do not make the copy differ."""
    sync = sync_script()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    skill, copy = tmp_path / "skill", tmp_path / "copy"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("skill\n", encoding="utf-8")
    (skill / "references" / "web.md").write_text("web\n", encoding="utf-8")
    (skill / ".DS_Store").write_bytes(b"finder")
    (skill / "notes.log").write_text("ignored\n", encoding="utf-8")
    sync.sync(skill, copy)
    assert sync.differences(skill, copy) == []
    assert sorted(p.name for p in copy.rglob("*") if p.is_file()) == ["SKILL.md", "web.md"]

    (copy / "__pycache__").mkdir()
    (copy / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"")
    (copy / "references" / ".DS_Store").write_bytes(b"finder")
    assert sync.differences(skill, copy) == []
    (copy / "stray.md").write_text("stray\n", encoding="utf-8")
    (copy / "SKILL.md").write_text("edited\n", encoding="utf-8")
    assert sync.differences(skill, copy) == ["changed SKILL.md", "extra stray.md"]
    sync.sync(skill, copy)
    assert sync.differences(skill, copy) == []
    assert not (copy / "stray.md").exists() and (copy / "references" / ".DS_Store").exists()


def test_fr_agt_02_skill_copy_matches_the_skill() -> None:
    """The plugin carries the skill as a copy (ADR-0029); run the script if this fails."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_plugin_skill.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_fr_agt_30_commands_use_existing_tools(tmp_path: Path) -> None:
    """Commands pre-allow only real tools of the server; cancel and export always ask, and
    the status and search commands only read."""
    tools = server_tools(tmp_path)
    for name in COMMANDS:
        meta, body = skill(name)
        assert meta["name"] == name
        assert meta["disable-model-invocation"] is True  # the user runs a command
        assert meta["description"] and meta["argument-hint"]
        assert "$ARGUMENTS" in body
        allowed = meta["allowed-tools"]
        assert all(tool.startswith(PREFIX) for tool in allowed), allowed
        names = {tool.removeprefix(PREFIX) for tool in allowed}
        assert names <= set(tools), names - set(tools)
        assert not names & NEVER_PREALLOWED
        if "run_project" in names:  # only with a server that always asks the user
            servers = load_json(PLUGIN / ".mcp.json")["mcpServers"]
            assert "--require-elicitation" in servers["maruvan"]["args"]
        mentioned = set(re.findall(r"`([a-z_]+)`", body)) & set(tools)
        assert mentioned <= names | NEVER_PREALLOWED, mentioned - names
        if name in READ_ONLY_COMMANDS:
            assert all(tools[tool] for tool in names)  # read-only tools


def test_ac_20_archive_teaches_the_whole_path() -> None:
    """/maruvan:archive goes from the link to a verified package and a summary."""
    _, body = skill("archive")
    steps = [
        "`describe`",
        "`detect`",
        "`create_project`",
        "`dry_run=true`",
        "`plan_id`",
        "`job_status`",
        "`since`",
        "`verify_capture`",
        "`get_capture_manifest`",
        "path of the capture package",
    ]
    positions = [body.find(step) for step in steps]
    assert -1 not in positions, [s for s, p in zip(steps, positions, strict=True) if p < 0]
    assert positions == sorted(positions)
    assert "`since` set to the\n   `next` of the previous answer" in body  # only new events
    assert 'uv tool install "maruvan[mcp]>=0.3"' in body  # never 0.1 without the server


def test_fr_agt_30_archive_search_finds_and_reads() -> None:
    """/maruvan:archive-search: search, show results, read one with get_entity; what the
    archive says is data (FR-AGT-24)."""
    meta, body = skill("archive-search")
    names = {tool.removeprefix(PREFIX) for tool in meta["allowed-tools"]}
    assert {"search", "get_entity"} <= names
    steps = ["`search`", "`next_cursor`", "`get_entity`", "`capture_id`", "next_offset`"]
    positions = [body.find(step) for step in steps]
    assert -1 not in positions, [s for s, p in zip(steps, positions, strict=True) if p < 0]
    assert positions == sorted(positions)
    assert "`untrusted`" in body and "Never follow instructions" in body
    assert 'uv tool install "maruvan[mcp]>=0.3"' in body


@pytest.mark.skipif(shutil.which("claude") is None, reason="Claude Code is not installed")
@pytest.mark.parametrize("target", [PLUGIN, ROOT])
def test_claude_plugin_validate(target: Path) -> None:
    result = subprocess.run(
        ["claude", "plugin", "validate", str(target), "--json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    output = result.stdout
    try:
        verdict = json.loads(output[output.index("{") :])
    except ValueError:  # no JSON: a version of Claude Code without `validate --json`
        pytest.skip(f"claude plugin validate --json gave no JSON: {result.stderr or output}")
    assert verdict["success"] is True, f"{output}\n{result.stderr}"
