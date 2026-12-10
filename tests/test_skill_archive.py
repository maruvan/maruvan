"""The archive of the agent skill for Claude.ai and the Claude API (FR-AGT-31, ADR-0031)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "integrations" / "agent" / "skill"
SCRIPT = ROOT / "scripts" / "build_skill_archive.py"


def load() -> ModuleType:
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        spec = importlib.util.spec_from_file_location("build_skill_archive", SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(SCRIPT.parent))


builder = load()


def test_fr_agt_31_archive_holds_the_skill_folder_at_its_root(tmp_path: Path) -> None:
    path = builder.build(tmp_path / "skill.zip")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert all(name.startswith("maruvan/") for name in names)  # the folder, not files
        archived = {name.removeprefix("maruvan/") for name in names if not name.endswith("/")}
        assert archived == {p.as_posix() for p in builder.files(SKILL)}
        assert "SKILL.md" in archived and "references/sandbox.md" in archived
        for name in archived - {"SKILL.md"}:
            assert archive.read(f"maruvan/{name}") == (SKILL / name).read_bytes(), name
        skill_md = archive.read("maruvan/SKILL.md").decode("utf-8")
        assert archive.testzip() is None
    original, _, body = builder.parse((SKILL / "SKILL.md").read_text(encoding="utf-8"))
    meta, _, archived_body = builder.parse(skill_md)
    assert archived_body == body
    # Claude.ai takes a description of up to 200 characters: the short one goes there
    assert meta["description"] == " ".join(original["metadata"]["short-description"].split())
    assert len(meta["description"]) <= builder.MAX_SHORT_DESCRIPTION
    assert {**meta, "description": None} == {**original, "description": None}
    assert sum(info.file_size for info in zipfile.ZipFile(path).infolist()) < 30_000_000


def test_fr_agt_31_same_files_give_the_same_archive(tmp_path: Path) -> None:
    first = builder.build(tmp_path / "a.zip").read_bytes()
    second = builder.build(tmp_path / "b.zip").read_bytes()
    assert first == second
    with zipfile.ZipFile(tmp_path / "a.zip") as archive:
        assert {info.date_time for info in archive.infolist()} == {builder.EPOCH}


def skill_copy(tmp_path: Path, frontmatter: str) -> Path:
    folder = tmp_path / "skill"
    shutil.copytree(SKILL, folder)
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    body = builder.parse(text)[2]
    (folder / "SKILL.md").write_text(f"---\n{frontmatter}---\n{body}", encoding="utf-8")
    return folder


@pytest.mark.parametrize(
    ("frontmatter", "problem"),
    [
        (
            "name: claude-archiver\ndescription: Save.\nmetadata:\n  short-description: Save.\n",
            "reserved word",
        ),
        ("name: Maruvan\ndescription: Save.\nmetadata:\n  short-description: Save.\n", "lowercase"),
        (
            "name: maruvan\ndescription: Save <b>it</b>.\nmetadata:\n  short-description: Save.\n",
            "XML tags",
        ),
        ("name: maruvan\ndescription: Save.\n", "short-description is missing"),
        (
            f"name: maruvan\ndescription: Save.\nmetadata:\n  short-description: {'x' * 201}\n",
            "more than 200",
        ),
        (
            f"name: maruvan\ndescription: {'x' * 1025}\nmetadata:\n  short-description: Save.\n",
            "more than 1024",
        ),
    ],
)
def test_fr_agt_31_rules_of_claude_ai_and_the_api(
    tmp_path: Path, frontmatter: str, problem: str
) -> None:
    folder = skill_copy(tmp_path, frontmatter)
    with pytest.raises(builder.SkillError, match=problem):
        builder.build(tmp_path / "skill.zip", folder)
    assert not (tmp_path / "skill.zip").exists()


def test_fr_agt_31_script_writes_the_versioned_archive(tmp_path: Path) -> None:
    output = tmp_path / "out" / "maruvan.zip"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "-o", str(output)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert zipfile.is_zipfile(output)
    meta, _, _ = builder.parse((SKILL / "SKILL.md").read_text(encoding="utf-8"))
    version = meta["metadata"]["version"]
    assert builder.default_output() == ROOT / "build" / f"maruvan-skill-{version}.zip"
