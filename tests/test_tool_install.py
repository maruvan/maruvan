"""Installing external tools into the managed folder with uv (FR-TOOL-03, FR-TOOL-09).

The tests use a fake uv, never the real one and never PyPI: it makes the layout of a uv
environment and the ``dist-info`` of the requested version, and logs its arguments.
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from maruvan_cli.app import app
from maruvan_core.toolinstall import INDEX_ENV, MARKER, UV_ENV, plan_install
from maruvan_core.tools import find_tool
from maruvan_strategies.external_tools import WPARC, YT_DLP
from wiki_servers import Reply, serve_app

FAKE_UV = r"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_UV_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
if os.environ.get("FAKE_UV_FAIL"):
    print("error: No solution found when resolving dependencies", file=sys.stderr)
    sys.exit(1)
windows = sys.platform == "win32"
python = f"python{sys.version_info.major}.{sys.version_info.minor}"
packages_folder = "Lib/site-packages" if windows else f"lib/{python}/site-packages"
if args[0] == "venv":
    env = Path(args[-1])
    (env / ("Scripts" if windows else "bin")).mkdir(parents=True)
    (env / packages_folder).mkdir(parents=True)
    (env / "pyvenv.cfg").write_text("home = /usr\n")
    sys.exit(0)
if args[:2] == ["pip", "install"]:
    env = Path(args[args.index("--python") + 1])
    packages = args[args.index("--python") + 2 :]
    for extra in packages[1:]:
        info = env / packages_folder / f"{extra}-4.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Name: {extra}\nVersion: 4.0\n")
    name, _, version = packages[0].partition("==")
    name = name.partition("[")[0]
    if os.environ.get("FAKE_UV_VERSION"):
        version = os.environ["FAKE_UV_VERSION"]
    info = env / packages_folder / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Name: {name}\nVersion: {version}\n")
    if windows:
        (env / "Scripts" / f"{name}.cmd").write_text(f"@echo {name} {version}\n")
    else:
        script = env / "bin" / name
        script.write_text(f"#!{sys.executable}\nprint('{name} {version}')\n")
        script.chmod(0o755)
    (env / packages_folder / "payload.bin").write_bytes(b"x" * 50_000)
    sys.exit(0)
print(f"unexpected arguments {args}", file=sys.stderr)
sys.exit(2)
"""


@pytest.fixture
def fake_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fake uv in ``MARUVAN_UV``, the managed folder in ``tmp_path/tools``; returns the
    log of its calls."""
    script = tmp_path / "bin" / "uv"
    script.parent.mkdir()
    script.write_text(f"#!{sys.executable}\n{FAKE_UV}", encoding="utf-8")
    script.chmod(0o755)
    if sys.platform == "win32":
        command = script.with_name("uv.cmd")
        command.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        script = command
    log = tmp_path / "uv.log"
    log.touch()
    monkeypatch.setenv(UV_ENV, str(script))
    monkeypatch.setenv("FAKE_UV_LOG", str(log))
    monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tmp_path / "tools"))
    return log


def calls(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def cli(*args: str) -> Any:
    return CliRunner().invoke(app, list(args))


def test_fr_tool_03_nothing_is_installed_without_a_yes(tmp_path: Path, fake_uv: Path) -> None:
    result = cli("tools", "install", "wparc", "--json")
    assert result.exit_code == 2
    document = json.loads(result.stdout)
    assert (
        "run again with --yes" in document["message"]
        and "wparc 1.0.10 (~20 MB)" in document["message"]
    )
    [plan] = document["plans"]
    assert plan["version"] == "1.0.10" and plan["size"] == "~20 MB" and not plan["installed"]
    assert plan["path"] == str(tmp_path / "tools" / "wparc" / "1.0.10")
    assert calls(fake_uv) == [] and not (tmp_path / "tools").exists()


def test_fr_tool_09_a_python_tool_gets_its_own_uv_environment(
    tmp_path: Path, fake_uv: Path
) -> None:
    result = cli("tools", "install", "wparc", "--yes", "--json")
    assert result.exit_code == 0, result.output
    [installed] = json.loads(result.stdout)["installed"]
    env = tmp_path / "tools" / "wparc" / "1.0.10"
    executable = env / ("Scripts/wparc.cmd" if sys.platform == "win32" else "bin/wparc")
    assert Path(installed["executable"].lower()) == Path(str(executable).lower())
    assert installed["bytes"] > 50_000
    record = json.loads((env / MARKER).read_text(encoding="utf-8"))
    assert record["installer"] == "uv" and record["version"] == "1.0.10"
    venv, pip = calls(fake_uv)
    assert venv[0] == "venv" and venv[venv.index("--python") + 1] == sys.executable
    assert pip[:2] == ["pip", "install"] and pip[-1] == "wparc==1.0.10"

    status = find_tool("wparc", tools_root=tmp_path / "tools", path="")
    assert (status.state, status.source, status.version) == ("ok", "managed", "1.0.10")
    shown = json.loads(cli("tools", "status", "wparc", "--json").stdout)
    [tool] = shown["tools"]
    assert tool["source"] == "managed" and tool["installable"] is True

    again = cli("tools", "install", "wparc", "--json")  # no --yes needed: nothing to do
    assert again.exit_code == 0
    assert json.loads(again.stdout)["up_to_date"][0]["installed"] is True
    assert len(calls(fake_uv)) == 2  # uv was not run again


def test_fr_tool_03_a_dependency_that_the_tool_does_not_declare(
    tmp_path: Path, fake_uv: Path
) -> None:
    # ydiskarc 1.1.0 imports tqdm without declaring it: alone, it cannot download anything
    refused = cli("tools", "install", "ydiskarc", "--json")
    assert refused.exit_code == 2
    document = json.loads(refused.stdout)
    assert "ydiskarc 1.1.0 with tqdm" in document["message"]
    assert document["plans"][0]["with"] == ["tqdm"]

    assert cli("tools", "install", "ydiskarc", "--yes").exit_code == 0
    assert calls(fake_uv)[-1][-2:] == ["ydiskarc==1.1.0", "tqdm"]
    again = cli("tools", "install", "ydiskarc", "--json")
    assert again.exit_code == 0 and json.loads(again.stdout)["up_to_date"]

    # an environment of an earlier Maruvan has the right version but no tqdm: made again
    env = tmp_path / "tools" / "ydiskarc" / "1.1.0"
    [tqdm] = env.glob("**/site-packages/tqdm-*.dist-info")
    shutil.rmtree(tqdm)
    repaired = cli("tools", "install", "ydiskarc", "--yes", "--json")
    assert repaired.exit_code == 0, repaired.output
    assert [t["tool"] for t in json.loads(repaired.stdout)["installed"]] == ["ydiskarc"]
    assert tqdm.is_dir()


def test_fr_tool_03_what_install_refuses(tmp_path: Path, fake_uv: Path, monkeypatch: Any) -> None:
    system_tool = cli("tools", "install", "readpst", "--yes")
    assert system_tool.exit_code == 2
    assert "not a Python tool that Maruvan installs" in system_tool.stderr
    assert "apt install pst-utils" in system_tool.stderr
    unknown = cli("tools", "install", "nothing", "--yes")
    assert unknown.exit_code == 2 and "unknown tool 'nothing'" in unknown.stderr

    monkeypatch.setenv("FAKE_UV_FAIL", "1")
    failed = cli("tools", "install", "ydiskarc", "--yes")
    assert failed.exit_code == 1
    assert "No solution found when resolving dependencies" in failed.stderr
    assert not (tmp_path / "tools" / "ydiskarc" / "1.1.0").exists()  # nothing half-made
    monkeypatch.delenv("FAKE_UV_FAIL")

    monkeypatch.setenv("FAKE_UV_VERSION", "9.9.9")  # uv put another version
    wrong = cli("tools", "install", "ydiskarc", "--yes")
    assert wrong.exit_code == 1 and "not 1.1.0" in wrong.stderr
    assert not (tmp_path / "tools" / "ydiskarc" / "1.1.0").exists()
    monkeypatch.delenv("FAKE_UV_VERSION")

    monkeypatch.setenv(UV_ENV, str(tmp_path / "no-uv-here"))
    no_uv = cli("tools", "install", "ydiskarc", "--yes")
    assert no_uv.exit_code == 4 and "needs uv" in no_uv.stderr


def test_fr_tool_03_update_replaces_older_versions_maruvan_installed(
    tmp_path: Path, fake_uv: Path
) -> None:
    root = tmp_path / "tools" / "wparc"
    old = root / "1.0.8"  # installed by an older Maruvan
    (old / "bin").mkdir(parents=True)
    (old / MARKER).write_text('{"version": "1.0.8"}', encoding="utf-8")
    own = root / "1.0.6"  # put there by hand: not Maruvan's to remove
    (own / "bin").mkdir(parents=True)

    refused = cli("tools", "update", "--json")
    assert refused.exit_code == 2
    assert [p["tool"] for p in json.loads(refused.stdout)["plans"]] == ["wparc"]

    updated = cli("tools", "update", "--yes", "--json")
    assert updated.exit_code == 0, updated.output
    [done] = json.loads(updated.stdout)["installed"]
    assert done["version"] == "1.0.10" and done["removed"] == [str(old)]
    assert (root / "1.0.10" / MARKER).exists() and not old.exists() and own.exists()

    nothing = cli("tools", "update", "--json")
    assert nothing.exit_code == 0
    assert [p["tool"] for p in json.loads(nothing.stdout)["up_to_date"]] == ["wparc"]


# --- a tool that follows platforms (FR-TOOL-04) ----------------------------------------------


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """An index of packages with one version of yt-dlp."""
    found: dict[str, Any] = {"version": "2026.12.30", "status": 200}

    def answer(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
        assert path == "/yt-dlp/json"
        document = json.dumps({"info": {"version": found["version"]}})
        return found["status"], {"Content-Type": "application/json"}, document.encode()

    with serve_app(answer) as (url, log):
        found["log"] = log
        monkeypatch.setenv(INDEX_ENV, url)
        yield found


def test_fr_tool_04_the_newest_version_is_installed(
    tmp_path: Path, fake_uv: Path, index: dict[str, Any]
) -> None:
    refused = cli("tools", "install", "yt-dlp", "--json")
    assert refused.exit_code == 2
    [plan] = json.loads(refused.stdout)["plans"]
    assert plan["version"] == "2026.12.30" and "note" not in plan  # seen before the yes
    assert cli("tools", "install", "yt-dlp", "--yes").exit_code == 0
    assert calls(fake_uv)[-1][-1] == "yt-dlp[default,deno]==2026.12.30"
    env = tmp_path / "tools" / "yt-dlp" / "2026.12.30"
    assert json.loads((env / MARKER).read_text())["extras"] == ["default", "deno"]
    assert json.loads(cli("tools", "update", "--json").stdout)["up_to_date"]

    index["version"] = "2027.1.5"
    updated = cli("tools", "update", "--yes", "--json")
    assert updated.exit_code == 0, updated.output
    [done] = json.loads(updated.stdout)["installed"]
    assert done["version"] == "2027.1.5" and done["removed"] == [str(env)]


def test_fr_tool_04_without_the_index(tmp_path: Path, fake_uv: Path, index: dict[str, Any]) -> None:
    pinned = YT_DLP.pinned
    index["status"] = 503
    installed = cli("tools", "install", "yt-dlp", "--yes")
    assert installed.exit_code == 0 and "did not answer as expected" in installed.stderr
    assert calls(fake_uv)[-1][-1] == f"yt-dlp[default,deno]=={pinned}"
    failed = cli("tools", "update", "yt-dlp", "--yes")
    assert failed.exit_code == 8 and "newest version of yt-dlp is not known" in failed.stderr

    index["status"] = 200
    newer = cli("tools", "update", "yt-dlp", "--yes")
    assert newer.exit_code == 0, newer.output
    index["status"] = 503
    count = len(calls(fake_uv))
    # no step back to the version of this Maruvan
    again = cli("tools", "install", "yt-dlp", "--json")
    assert again.exit_code == 0
    [known] = json.loads(again.stdout)["up_to_date"]
    assert known["version"] == "2026.12.30" and len(calls(fake_uv)) == count


@pytest.mark.parametrize("version", ["../../x", "", "latest"])
def test_fr_tool_04_the_index_names_no_folder(
    fake_uv: Path, index: dict[str, Any], version: str
) -> None:
    index["version"] = version
    assert cli("tools", "update", "yt-dlp", "--yes").exit_code in (2, 8)
    plan = plan_install(YT_DLP, Path("tools"))
    assert plan.version == YT_DLP.pinned and "gives no version" in plan.note


def test_fr_tool_04_a_version_that_is_not_supported(
    monkeypatch: pytest.MonkeyPatch, index: dict[str, Any]
) -> None:
    index["version"] = "2099.1.1"
    spec = replace(YT_DLP, versions=">=2025.11.12,<2099")
    plan = plan_install(spec, Path("tools"))
    assert plan.version == spec.pinned and "2099.1.1 is not supported" in plan.note


def test_fr_tool_04_an_old_version_is_told() -> None:
    day = dt.date(2027, 1, 1)
    assert YT_DLP.age_note("2026.12.12", day) == ""
    assert "92 days old" in YT_DLP.age_note("2026.10.1", day)
    assert "maruvan tools update yt-dlp" in YT_DLP.age_note("2026.9.1.232", day)
    assert YT_DLP.age_note("nightly", day) == "" and YT_DLP.age_note(None, day) == ""
    assert WPARC.age_note("1.0.1", day) == ""
