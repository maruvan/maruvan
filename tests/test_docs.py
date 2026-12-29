"""Documentation checks: the generated strategy reference, relative links and the rules for coding
agents."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parent.parent
RULES = sorted((ROOT / ".claude" / "rules").rglob("*.md"))
DOCS = [
    ROOT / "README.md",
    ROOT / "README.ru.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "CLAUDE.md",
    *RULES,
    *sorted((ROOT / "docs").rglob("*.md")),
    *sorted((ROOT / "changes").glob("*.md")),
]
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_FRONT_MATTER = re.compile(r"\A---\n(.*?\n)---\n", re.DOTALL)

# every session of a coding agent loads CLAUDE.md; a longer rule is cut when it is loaded
MAX_LINES = 200
MAX_RULE_CHARACTERS = 40_000


def test_strategy_reference_is_current() -> None:
    """docs/reference/strategies.md matches `maruvan describe` (regenerate it if not)."""
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "gen_strategy_reference.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _without_code(text: str) -> list[str]:
    """Lines outside fenced code blocks, with inline code removed."""
    lines, fenced = [], False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            lines.append(re.sub(r"`[^`]*`", "", line))
    return lines


def _slug(heading: str) -> str:
    """GitHub-style anchor of a heading."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # [text](link) -> text
    text = re.sub(r"[^\w\- ]", "", text.replace("`", "").lower())
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    fenced = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        match = None if fenced else _HEADING.match(line)
        if match:
            slug = _slug(match.group(2))
            n = counts.get(slug, 0)
            counts[slug] = n + 1
            anchors.add(slug if n == 0 else f"{slug}-{n}")
    return anchors


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_resolve(doc: Path) -> None:
    """Relative links in README.md and docs/ point at existing files and headings."""
    # the lines of a change go into CHANGELOG.md as they are (changes/README.md)
    change = doc.parent.name == "changes" and doc.name != "README.md"
    folder = ROOT if change else doc.parent
    broken = []
    for line in _without_code(doc.read_text(encoding="utf-8")):
        for target in _LINK.findall(line):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target):  # https:, mailto: and the like
                continue
            path_part, _, anchor = target.partition("#")
            resolved = (folder / path_part).resolve() if path_part else doc
            if not resolved.exists():
                broken.append(f"{target}: no such file")
            elif anchor and resolved.suffix == ".md" and anchor not in _anchors(resolved):
                broken.append(f"{target}: no such heading")
    assert not broken, f"{doc.relative_to(ROOT)}: " + "; ".join(broken)


def test_instructions_for_agents_stay_short() -> None:
    """CLAUDE.md has only what every session needs, and names every rule of .claude/rules/."""
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < MAX_LINES, "move notes into the rules of their subjects"
    assert RULES
    assert [rule.name for rule in RULES if f"`{rule.name}`" not in text] == []


@pytest.mark.parametrize("rule", RULES, ids=lambda p: str(p.relative_to(ROOT)))
def test_rules_for_agents_are_loaded(rule: Path) -> None:
    """A rule is loaded with a file that its `paths` name, so every pattern matches a file."""
    text = rule.read_text(encoding="utf-8")
    front_matter = _FRONT_MATTER.match(text)
    assert front_matter, "without `paths` every session loads the rule"
    paths = YAML(typ="safe").load(front_matter[1])["paths"]
    assert paths and isinstance(paths, list)
    unused = [path for path in paths if not any(file.is_file() for file in ROOT.glob(path))]
    assert unused == []
    assert len(text) <= MAX_RULE_CHARACTERS
