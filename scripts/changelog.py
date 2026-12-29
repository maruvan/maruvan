"""Put the changes of `changes/` into CHANGELOG.md.

A change that a user notices has a file of its own in `changes/`, with the headings and entries of
the changelog, so pull requests that are open at the same time do not edit the same lines
(`changes/README.md`). Without options this prints what the next release would say: the
entries under `Unreleased` in CHANGELOG.md, then those of the files, by the name of the file:

    uv run python scripts/changelog.py

With `--check` it only checks the files and exits with 1 when one is wrong;
tests/test_changelog.py runs it that way. `--release` makes the section of a version,
leaves `Unreleased` empty, updates the links at the end and deletes the files:

    uv run python scripts/changelog.py --release 0.6.0
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = ROOT / "CHANGELOG.md"
CHANGES = ROOT / "changes"
KINDS = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
"""The headings of Keep a Changelog, in the order of a section."""
_UNRELEASED = re.compile(r"^## \[Unreleased\]\n(.*?)(?=^## \[)", re.MULTILINE | re.DOTALL)
_LINK = re.compile(r"^\[Unreleased\]: (?P<compare>\S+/compare/)(?P<last>\S+)\.\.\.HEAD$", re.M)

Entries = dict[str, list[str]]
"""The text under each heading, in the order it was read."""


class ChangelogError(Exception):
    """A file that does not have the format of the changelog."""


def fragments(folder: Path) -> list[Path]:
    """The files of the changes, by name."""
    return sorted(path for path in folder.glob("*.md") if path.name != "README.md")


def parse(text: str, name: str) -> Entries:
    """The entries of a file or a section; `name` is for the messages."""
    entries: Entries = {}
    kind = None
    lines: list[str] = []

    def close() -> None:
        if kind is None:
            return
        body = "\n".join(lines).strip("\n")
        if not body.startswith("- "):
            raise ChangelogError(f"{name}: '### {kind}' needs a list of entries ('- …')")
        entries.setdefault(kind, []).append(body)

    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("#"):
            close()
            heading = line.removeprefix("### ")
            if heading not in KINDS:
                raise ChangelogError(
                    f"{name}:{number}: {line!r} is not one of '### {' | '.join(KINDS)}'"
                )
            kind, lines = heading, []
        elif kind is not None:
            if line and not line.startswith(("- ", "  ")):
                raise ChangelogError(f"{name}:{number}: an entry begins with '- ' or two spaces")
            lines.append(line.rstrip())
        elif line.strip():
            raise ChangelogError(f"{name}:{number}: text before the first '### ' heading")
    close()
    return entries


def read_fragments(folder: Path) -> Entries:
    """The entries of all files, every error of them in one message."""
    entries: Entries = {}
    errors = []
    for path in fragments(folder):
        try:
            found = parse(path.read_text(encoding="utf-8"), f"{folder.name}/{path.name}")
            if not found:
                raise ChangelogError(f"{folder.name}/{path.name}: no entries")
        except ChangelogError as error:
            errors.append(str(error))
            continue
        for kind, bodies in found.items():
            entries.setdefault(kind, []).extend(bodies)
    if errors:
        raise ChangelogError("\n".join(errors))
    return entries


def unreleased(changelog: str, folder: Path) -> str:
    """The text of the next section: what CHANGELOG.md has under `Unreleased`, then the files."""
    match = _UNRELEASED.search(changelog)
    if match is None:
        raise ChangelogError("CHANGELOG.md: no section '## [Unreleased]' before a release")
    entries = parse(match[1], "CHANGELOG.md, Unreleased")
    for kind, bodies in read_fragments(folder).items():
        entries.setdefault(kind, []).extend(bodies)
    return "\n\n".join(
        f"### {kind}\n\n" + "\n".join(entries[kind]) for kind in KINDS if kind in entries
    )


def released(changelog: str, folder: Path, version: str, day: date) -> str:
    """CHANGELOG.md with the section of `version` and an empty `Unreleased` above it."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ChangelogError(f"{version!r} is not a version such as 0.6.0")
    if f"## [{version}]" in changelog:
        raise ChangelogError(f"CHANGELOG.md: {version} is there already")
    body = unreleased(changelog, folder)
    if not body:
        raise ChangelogError("nothing changed since the last release")
    link = _LINK.search(changelog)
    if link is None:
        raise ChangelogError("CHANGELOG.md: no link '[Unreleased]: …/compare/…...HEAD'")
    compare, last = link["compare"], link["last"]
    links = f"[Unreleased]: {compare}v{version}...HEAD\n[{version}]: {compare}{last}...v{version}"
    section = f"## [Unreleased]\n\n## [{version}] - {day.isoformat()}\n\n{body}\n\n"
    # as functions: a text with a backslash is not a template
    changelog = _LINK.sub(lambda _: links, changelog, count=1)
    return _UNRELEASED.sub(lambda _: section, changelog, count=1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="only check the files of changes/")
    action.add_argument("--release", metavar="VERSION", help="write the section of this version")
    parser.add_argument(
        "--date", type=date.fromisoformat, default=date.today(), help="day of the release (today)"
    )
    args = parser.parse_args()
    changelog = CHANGELOG.read_text(encoding="utf-8")
    try:
        if args.release is None:
            text = unreleased(changelog, CHANGES)
            if not args.check:
                print(text)
            return 0
        done = fragments(CHANGES)
        CHANGELOG.write_text(
            released(changelog, CHANGES, args.release, args.date), encoding="utf-8", newline="\n"
        )
    except ChangelogError as error:
        print(error, file=sys.stderr)
        return 1
    for path in done:
        path.unlink()
    print(f"CHANGELOG.md has {args.release}; {len(done)} files of changes/ are in it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
