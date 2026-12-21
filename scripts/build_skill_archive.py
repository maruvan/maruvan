"""Build the ZIP archive of the agent skill for Claude.ai and the Claude API (FR-AGT-31).

Claude.ai takes a custom skill as a ZIP with the skill folder at its root, named like the
skill; the Skills API (`POST /v1/skills`) takes the same archive. The archive holds the files
of `integrations/agent/skill/` that git keeps, under `maruvan/`, with one change: Claude.ai
allows a description of 200 characters, so `description` of the archived `SKILL.md` is
`metadata.short-description` of the original. See ADR-0031.

    uv run python scripts/build_skill_archive.py

writes `build/maruvan-skill-VERSION.zip`; `-o PATH` chooses another file. The archive is
the same, byte for byte, for the same files: entries are sorted and dated 1980-01-01.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_plugin_skill import ROOT, SKILL, files

NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
RESERVED = ("anthropic", "claude")
XML_TAG = re.compile(r"<[^<>]+>")
MAX_NAME = 64
MAX_DESCRIPTION = 1024
"""Of the Agent Skills format and the Skills API."""
MAX_SHORT_DESCRIPTION = 200
"""Of a custom skill uploaded to Claude.ai."""
MAX_TOTAL_BYTES = 30_000_000
"""The Skills API takes up to 30 MB, uncompressed."""
EPOCH = (1980, 1, 1, 0, 0, 0)
FRONTMATTER = re.compile(r"\A---\n(.*?\n)---\n", re.DOTALL)


class SkillError(ValueError):
    """The skill breaks a rule of Claude.ai or the Skills API."""


def parse(text: str) -> tuple[dict[str, Any], str, str]:
    """Frontmatter of ``SKILL.md`` as data and as text, and the body."""
    match = FRONTMATTER.match(text)
    if match is None:
        raise SkillError("SKILL.md must start with YAML frontmatter between --- lines")
    data = YAML(typ="safe", pure=True).load(match.group(1))
    if not isinstance(data, dict):
        raise SkillError("the frontmatter of SKILL.md must be a mapping")
    return data, match.group(1), text[match.end() :]


def check(meta: dict[str, Any]) -> None:
    """The rules for ``name`` and both descriptions."""
    name = meta.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > MAX_NAME:
        raise SkillError(f"name {name!r}: up to {MAX_NAME} lowercase letters, digits and hyphens")
    if any(word in name for word in RESERVED):
        raise SkillError(f"name {name!r} holds a reserved word: {', '.join(RESERVED)}")
    metadata = meta.get("metadata") or {}
    texts = {
        "description": (meta.get("description"), MAX_DESCRIPTION),
        "metadata.short-description": (metadata.get("short-description"), MAX_SHORT_DESCRIPTION),
    }
    for field, (value, limit) in texts.items():
        if not isinstance(value, str) or not value.strip():
            raise SkillError(f"{field} is missing")
        if len(value) > limit:
            raise SkillError(f"{field} has {len(value)} characters, more than {limit}")
        if XML_TAG.search(value):
            raise SkillError(f"{field} must hold no XML tags")


def archived_skill_md(text: str) -> str:
    """``SKILL.md`` for the archive: the short description in place of the long one."""
    meta, raw, body = parse(text)
    check(meta)
    lines = raw.splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if line.startswith("description:"))
    end = start + 1
    while end < len(lines) and lines[end].startswith((" ", "\t")):
        end += 1
    short = " ".join(meta["metadata"]["short-description"].split())
    # a JSON string is a double-quoted YAML scalar
    lines[start:end] = [f"description: {json.dumps(short, ensure_ascii=False)}\n"]
    result = "---\n" + "".join(lines) + "---\n" + body
    archived, _, _ = parse(result)
    if archived["description"] != short or {**archived, "description": None} != {
        **meta,
        "description": None,
    }:
        raise SkillError("could not replace the description in the frontmatter")
    return result


def build(output: Path, skill: Path = SKILL) -> Path:
    """Write the archive of ``skill`` to ``output``; the same files give the same bytes."""
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    meta, _, _ = parse(text)
    check(meta)
    folder = meta["name"]
    contents: dict[str, bytes] = {}
    for path in sorted(files(skill), key=lambda p: p.as_posix()):
        data = (skill / path).read_bytes()
        if path.as_posix() == "SKILL.md":
            data = archived_skill_md(text).encode("utf-8")
        contents[path.as_posix()] = data
    if "SKILL.md" not in contents:
        raise SkillError(f"{skill} has no SKILL.md that git keeps")
    total = sum(len(data) for data in contents.values())
    if total > MAX_TOTAL_BYTES:
        raise SkillError(f"the skill has {total} bytes, more than {MAX_TOTAL_BYTES}")
    folders = {folder} | {
        f"{folder}/{parent.as_posix()}"
        for name in contents
        for parent in Path(name).parents
        if parent != Path(".")
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in sorted(folders):
            entry = zipfile.ZipInfo(name + "/", date_time=EPOCH)
            entry.external_attr = (0o40755 << 16) | 0x10
            archive.writestr(entry, b"")
        for name, data in contents.items():
            entry = zipfile.ZipInfo(f"{folder}/{name}", date_time=EPOCH)
            entry.external_attr = 0o100644 << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, data)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(buffer.getvalue())
    return output


def default_output(skill: Path = SKILL) -> Path:
    meta, _, _ = parse((skill / "SKILL.md").read_text(encoding="utf-8"))
    version = (meta.get("metadata") or {}).get("version", "dev")
    return ROOT / "build" / f"{meta.get('name', 'skill')}-skill-{version}.zip"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-o", "--output", type=Path, help="the ZIP file to write")
    args = parser.parse_args()
    try:
        path = build(args.output or default_output())
    except SkillError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        shown = path.resolve().relative_to(ROOT)
    except ValueError:
        shown = path
    print(f"wrote {shown} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
