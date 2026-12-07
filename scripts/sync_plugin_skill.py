"""Copy the agent skill into the Claude Code plugin (ADR-0029).

A plugin is copied into the cache of Claude Code without the files outside its folder, so
the plugin carries its own copy of `integrations/agent/skill/` under `skills/maruvan/`.
Edit the original skill, then run:

    uv run python scripts/sync_plugin_skill.py

With `--check` it writes nothing and exits with 1 when the copy differs;
tests/test_claude_plugin.py runs it that way. Only the files git keeps count: tracked ones
and new ones not yet added, never the ones it ignores (`.DS_Store`, `__pycache__`).
"""

from __future__ import annotations

import argparse
import filecmp
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "integrations" / "agent" / "skill"
COPY = ROOT / "integrations" / "agent" / "plugin" / "skills" / "maruvan"
LITTER = {".DS_Store", "Thumbs.db", "__pycache__"}
"""Names left by the system or Python; skipped even where git does not ignore them."""


def files(folder: Path) -> set[Path]:
    """Files of the folder that git does not ignore, relative to it."""
    if not folder.is_dir():
        return set()
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."],
            cwd=folder,
            capture_output=True,
            check=True,
        ).stdout.decode()
        found = {Path(name) for name in listed.split("\0") if name}
    except (OSError, subprocess.CalledProcessError):  # not a git checkout
        found = {path.relative_to(folder) for path in folder.rglob("*")}
    return {
        path
        for path in found
        if (folder / path).is_file()
        and not LITTER & set(path.parts)
        and path.suffix not in {".pyc", ".pyo"}
    }


def differences(skill: Path = SKILL, copy: Path = COPY) -> list[str]:
    """Paths of the copy that are missing, extra or changed."""
    original, copied = files(skill), files(copy)
    changed = [
        path
        for path in original & copied
        if not filecmp.cmp(skill / path, copy / path, shallow=False)
    ]
    return sorted(
        [f"missing {path}" for path in original - copied]
        + [f"extra {path}" for path in copied - original]
        + [f"changed {path}" for path in changed]
    )


def sync(skill: Path = SKILL, copy: Path = COPY) -> None:
    """Make the copy match the skill; files git ignores in the copy are left alone."""
    original = files(skill)
    for path in files(copy) - original:
        (copy / path).unlink()
    for path in sorted(original):
        target = copy / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill / path, target)
    for folder in sorted((p for p in copy.rglob("*") if p.is_dir()), reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only compare; exit 1 on a difference")
    args = parser.parse_args()
    found = differences()
    if args.check:
        for line in found:
            print(line, file=sys.stderr)
        if found:
            print("run: uv run python scripts/sync_plugin_skill.py", file=sys.stderr)
        return 1 if found else 0
    sync()
    print(f"copied {SKILL.relative_to(ROOT)} to {COPY.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
