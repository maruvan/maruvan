"""The Claude Code plugin of Maruvan (FR-AGT-30, AC-20, ADR-0029).

The plugin bundles the agent skill, the MCP server and two commands. These checks run
without a network and without Claude Code; `claude plugin validate` runs only when the
`claude` command is installed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from ruamel.yaml import YAML

from maruvan_cli.mcp.server import ServerConfig, build_server

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "integrations" / "agent" / "plugin"
PREFIX = "mcp__plugin_maruvan_maruvan__"
COMMANDS = ("archive", "archive-status")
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
    servers = load_json(PLUGIN / ".mcp.json")["mcpServers"]
    assert servers == {"maruvan": {"command": "maruvan", "args": ["mcp"]}}


def test_marketplace_lists_the_plugin() -> None:
    marketplace = load_json(ROOT / ".claude-plugin" / "marketplace.json")
    (entry,) = marketplace["plugins"]
    assert entry["name"] == "maruvan"
    assert entry["source"] == "./integrations/agent/plugin"
    assert (ROOT / entry["source"]).resolve() == PLUGIN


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
    the status command only reads."""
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
        mentioned = set(re.findall(r"`([a-z_]+)`", body)) & set(tools)
        assert mentioned <= names | NEVER_PREALLOWED, mentioned - names
        if name == "archive-status":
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
        "`verify_capture`",
        "`get_capture_manifest`",
        "path of the capture package",
    ]
    positions = [body.find(step) for step in steps]
    assert -1 not in positions, [s for s, p in zip(steps, positions, strict=True) if p < 0]
    assert positions == sorted(positions)
    assert 'uv tool install "maruvan[mcp]"' in body  # what to do without the server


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
    verdict = json.loads(result.stdout)
    assert verdict["success"] is True, result.stdout
