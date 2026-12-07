"""Copy the agent skill into the Claude Code plugin (ADR-0029).

A plugin is copied into the cache of Claude Code without the files outside its folder, so
the plugin carries its own copy of `integrations/agent/skill/` under `skills/maruvan/`.
Edit the original skill, then run:

    uv run python scripts/sync_plugin_skill.py

With `--check` it writes nothing and exits with 1 when the copy differs;
tests/test_claude_plugin.py runs it that way.
"""

from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "integrations" / "agent" / "skill"
COPY = ROOT / "integrations" / "agent" / "plugin" / "skills" / "maruvan"


def files(folder: Path) -> set[Path]:
    if not folder.is_dir():
        return set()
    return {path.relative_to(folder) for path in folder.rglob("*") if path.is_file()}


def differences() -> list[str]:
    """Paths of the copy that are missing, extra or changed."""
    original, copy = files(SKILL), files(COPY)
    changed = [
        path
        for path in original & copy
        if not filecmp.cmp(SKILL / path, COPY / path, shallow=False)
    ]
    return sorted(
        [f"missing {path}" for path in original - copy]
        + [f"extra {path}" for path in copy - original]
        + [f"changed {path}" for path in changed]
    )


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
    if COPY.exists():
        shutil.rmtree(COPY)
    shutil.copytree(SKILL, COPY)
    print(f"copied {SKILL.relative_to(ROOT)} to {COPY.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
