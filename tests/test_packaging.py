"""Packaging checks for PyPI (AC-01): versions, pins, license files, dependency licenses."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from email.message import Message
from functools import cache
from importlib.metadata import packages_distributions
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from ruamel.yaml import YAML

from maruvan_core import __version__

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = {
    "maruvan-schemas": ROOT / "schemas",
    "maruvan-core": ROOT / "packages" / "maruvan-core",
    "maruvan-strategies": ROOT / "packages" / "maruvan-strategies",
    "maruvan-replay": ROOT / "packages" / "maruvan-replay",
    "maruvan": ROOT / "packages" / "maruvan-cli",
}
OWN_CODE = [name for name in PACKAGES if name != "maruvan-replay"]
"""The packages with code of Maruvan. ``maruvan-replay`` has only ReplayWeb.page (ADR-0038)."""
MODULES = {
    "maruvan_schemas": "maruvan-schemas",
    "maruvan_core": "maruvan-core",
    "maruvan_strategies": "maruvan-strategies",
    "maruvan_cli": "maruvan",
}
ROOT_LICENSES = ("LICENSE-MIT", "LICENSE-APACHE")
REPOSITORY = "https://github.com/maruvan/maruvan"


@cache
def pyproject(name: str) -> dict[str, Any]:
    with (PACKAGES[name] / "pyproject.toml").open("rb") as file:
        data: dict[str, Any] = tomllib.load(file)["project"]
    return data


def requirements(name: str) -> list[Requirement]:
    project = pyproject(name)
    lines = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        lines.extend(extra)
    return [Requirement(line) for line in lines]


@cache
def check_licenses() -> ModuleType:
    path = ROOT / "scripts" / "check_licenses.py"
    spec = importlib.util.spec_from_file_location("check_licenses", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up
    spec.loader.exec_module(module)
    return module


# --- versions and pins -------------------------------------------------------------------


@pytest.mark.parametrize("name", PACKAGES)
def test_ac_01_package_version_is_the_shared_version(name: str) -> None:
    assert pyproject(name)["name"] == name
    assert pyproject(name)["version"] == __version__


def test_ac_01_skill_version_is_the_shared_version() -> None:
    text = (ROOT / "integrations" / "agent" / "skill" / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match
    assert YAML(typ="safe").load(match.group(1))["metadata"]["version"] == __version__


def test_ac_01_plugin_version_is_the_shared_version() -> None:
    """ADR-0029: Claude Code updates the plugin when this version changes."""
    manifest = ROOT / "integrations" / "agent" / "plugin" / ".claude-plugin" / "plugin.json"
    assert json.loads(manifest.read_text(encoding="utf-8"))["version"] == __version__


def test_ac_01_lock_has_the_shared_version() -> None:
    """`uv lock` ran after the last version bump."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = {p["name"]: p["version"] for p in lock["package"] if p["name"] in PACKAGES}
    assert versions == dict.fromkeys(PACKAGES, __version__)


@pytest.mark.parametrize("name", PACKAGES)
def test_ac_01_internal_dependencies_are_pinned(name: str) -> None:
    internal = [r for r in requirements(name) if canonicalize_name(r.name) in PACKAGES]
    for requirement in internal:
        assert str(requirement.specifier) == f"=={__version__}", str(requirement)


# --- metadata and license files ----------------------------------------------------------


@pytest.mark.parametrize("name", OWN_CODE)
def test_nfr_lic_01_license_and_files(name: str) -> None:
    project = pyproject(name)
    assert project["license"] == "MIT OR Apache-2.0"
    declared = project["license-files"]
    assert set(ROOT_LICENSES) <= set(declared)
    for path in declared:
        assert (PACKAGES[name] / path).is_file(), path
    for license_file in ROOT_LICENSES:
        copy = (PACKAGES[name] / license_file).read_bytes()
        assert copy == (ROOT / license_file).read_bytes(), f"{name}/{license_file} differs"


def test_nfr_lic_01_bundled_licenses_are_declared() -> None:
    strategies = pyproject("maruvan-strategies")["license-files"]
    assert "src/maruvan_strategies/ignore_sets/LICENSE-grab-site" in strategies
    declared = pyproject("maruvan")["license-files"]
    assert {"THIRD_PARTY_LICENSES", "src/maruvan_cli/serve/ui/licenses.txt"} <= set(declared)


def test_nfr_lic_04_replayweb_page_is_a_component_of_its_own() -> None:
    """ADR-0001, ADR-0038: unmodified, with its license and the source of these versions, in
    a package that no other one needs or imports."""
    project = pyproject("maruvan-replay")
    assert project["license"] == "AGPL-3.0-or-later" and project["dependencies"] == []
    folder = PACKAGES["maruvan-replay"] / "src" / "maruvan_replay"
    assert project["license-files"] == ["src/maruvan_replay/LICENSE"]
    about = json.loads((folder / "replaywebpage.json").read_text(encoding="utf-8"))
    assert {p.name for p in folder.iterdir()} == {*about["sha256"], "replaywebpage.json"}
    for name, digest in about["sha256"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest, name
    readme = (PACKAGES["maruvan-replay"] / "README.md").read_text(encoding="utf-8")
    for part in (about, about["wabac.js"]):
        assert part["license"] == "AGPL-3.0-or-later" and part["version"] in readme
        assert re.fullmatch(r"https://github\.com/webrecorder/.+/tree/[0-9a-f]{40}", part["source"])
        assert part["source"] in readme
    assert (
        f"wabac.js {about['wabac.js']['version']}".encode() in (folder / "sw.js").read_bytes()[:300]
    )
    for name in OWN_CODE:
        required = pyproject(name).get("dependencies", [])
        assert not [line for line in required if line.startswith("maruvan-replay")]
        for path in (PACKAGES[name] / "src").rglob("*.py"):
            code = path.read_text(encoding="utf-8")
            assert not re.search(r"^\s*(import|from) maruvan_replay", code, re.MULTILINE), path


@pytest.mark.parametrize("name", PACKAGES)
def test_ac_01_metadata_has_no_personal_data(name: str) -> None:
    project = pyproject(name)
    assert project["authors"] == [{"name": "Maruvan contributors"}]
    assert "maintainers" not in project
    assert "@" not in (PACKAGES[name] / "pyproject.toml").read_text(encoding="utf-8")
    assert all(url.startswith(REPOSITORY) for url in project["urls"].values())
    assert project["classifiers"] and project["keywords"]
    assert not [c for c in project["classifiers"] if c.startswith("License ::")]  # PEP 639


# --- dependency licenses (NFR-LIC-02, NFR-LIC-03) ----------------------------------------


def test_nfr_lic_02_licenses_allowed_and_third_party_licenses_current() -> None:
    """Regenerate with `uv run python scripts/check_licenses.py --write` when this fails."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_licenses.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("expression", "allowed"),
    [
        ("MIT", True),
        ("MIT AND PSF-2.0", True),
        ("Apache-2.0 OR BSD-2-Clause", True),
        ("(MIT OR GPL-3.0-only) AND BSD-3-Clause", True),
        ("Apache-2.0 WITH LLVM-exception", True),
        ("GPL-3.0-only", False),
        ("MIT AND GPL-2.0-or-later", False),
        ("LicenseRef-Proprietary", False),
        ("mit or apache-2.0", True),
    ],
)
def test_nfr_lic_03_allow_list(expression: str, allowed: bool) -> None:
    assert check_licenses().is_allowed(expression) is allowed


def _metadata(license: str | None = None, *classifiers: str) -> Message:
    message = Message()
    if license is not None:
        message["License"] = license
    for classifier in classifiers:
        message["Classifier"] = classifier
    return message


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        (_metadata("Apache 2.0"), "Apache-2.0"),
        (_metadata("MPL-2.0"), "MPL-2.0"),
        (_metadata(None, "License :: OSI Approved :: MIT License"), "MIT"),
        (_metadata("License :: OSI Approved :: MIT License"), "MIT"),
        (_metadata("Copyright (c) someone\n\nPermission is hereby granted..."), None),
        (_metadata("BSD", "License :: OSI Approved :: BSD License"), None),
    ],
)
def test_nfr_lic_02_license_from_metadata(metadata: Message, expected: str | None) -> None:
    module = check_licenses()
    if expected is None:
        with pytest.raises(module.LicenseError):
            module.license_of("example", metadata)
    else:
        assert module.license_of("example", metadata) == expected


def declared(name: str) -> set[str]:
    """Distributions a package may import: what it declares, and what the Maruvan packages it
    depends on declare."""
    found: set[str] = set()
    for requirement in requirements(name):
        distribution = canonicalize_name(requirement.name)
        found.add(distribution)
        if distribution in PACKAGES and distribution != name:
            found |= declared(distribution)
    return found


@pytest.mark.parametrize("name", sorted(PACKAGES))
def test_every_import_is_a_declared_dependency(name: str) -> None:
    """A module that only comes along with another dependency can go away with its next
    version: ``click`` did when Typer stopped depending on it."""
    distributions = {**packages_distributions(), **{m: [d] for m, d in MODULES.items()}}
    allowed = declared(name) | {canonicalize_name(name)}
    undeclared: set[str] = set()
    for path in (PACKAGES[name] / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.partition(".")[0]
                if top in sys.stdlib_module_names:
                    continue
                owners = {canonicalize_name(d) for d in distributions.get(top, [top])}
                if not owners & allowed:
                    undeclared.add(f"{path.relative_to(ROOT)}: {module}")
    assert not undeclared
