"""The changes of `changes/` and how a release puts them into CHANGELOG.md (NFR-MAINT-06)."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "changelog.py"
CHANGELOG = """# Changelog

What changed.

## [Unreleased]

### Fixed

- An entry that was written
  into the changelog itself.

## [0.5.0] - 2026-12-29

### Added

- Old.

[Unreleased]: https://example.org/compare/v0.5.0...HEAD
[0.5.0]: https://example.org/compare/v0.4.1...v0.5.0
"""


def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("changelog", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def changes(tmp_path: Path) -> Path:
    folder = tmp_path / "changes"
    folder.mkdir()
    (folder / "README.md").write_text("# How it works\n", encoding="utf-8")
    (folder / "b-crawl.md").write_text(
        "### Fixed\n\n- **Crawl** `C:\\new` (FR-1).\n\n### Added\n\n- One.\n- Two.\n",
        encoding="utf-8",
    )
    (folder / "a-section.md").write_text("### Added\n\n- Section.\n", encoding="utf-8")
    return folder


def test_changes_of_this_repository_are_right() -> None:
    """Every file of changes/ can go into the changelog of the next release."""
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_a_release_takes_the_changelog_and_the_files(changes: Path) -> None:
    text = script().released(CHANGELOG, changes, "0.6.0", date(2027, 1, 15))
    assert (
        text
        == """# Changelog

What changed.

## [Unreleased]

## [0.6.0] - 2027-01-15

### Added

- Section.
- One.
- Two.

### Fixed

- An entry that was written
  into the changelog itself.
- **Crawl** `C:\\new` (FR-1).

## [0.5.0] - 2026-12-29

### Added

- Old.

[Unreleased]: https://example.org/compare/v0.6.0...HEAD
[0.6.0]: https://example.org/compare/v0.5.0...v0.6.0
[0.5.0]: https://example.org/compare/v0.4.1...v0.5.0
"""
    )


def test_the_release_after_it_starts_empty(changes: Path) -> None:
    module = script()
    text = module.released(CHANGELOG, changes, "0.6.0", date(2027, 1, 15))
    for path in module.fragments(changes):
        path.unlink()
    assert module.unreleased(text, changes) == ""
    with pytest.raises(module.ChangelogError, match="nothing changed"):
        module.released(text, changes, "0.6.1", date(2027, 1, 16))


@pytest.mark.parametrize("version", ["0.5.0", "0.6", "v0.6.0", "0.6.0.dev0"])
def test_a_release_needs_a_new_version(changes: Path, version: str) -> None:
    module = script()
    with pytest.raises(module.ChangelogError):
        module.released(CHANGELOG, changes, version, date(2027, 1, 15))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "no entries"),
        ("- An entry without a heading.\n", "before the first"),
        ("### Improved\n\n- A heading of its own.\n", "is not one of"),
        ("## [Unreleased]\n\n### Added\n\n- One.\n", "is not one of"),
        ("### Added\n\nA text without a list.\n", "an entry begins with"),
        ("### Added\n\n### Fixed\n\n- One.\n", "needs a list"),
        ("### Added\n\n  - Too deep.\n", "needs a list"),
    ],
)
def test_a_wrong_file_is_named(changes: Path, text: str, message: str) -> None:
    module = script()
    (changes / "wrong.md").write_text(text, encoding="utf-8")
    with pytest.raises(module.ChangelogError, match=message) as error:
        module.unreleased(CHANGELOG, changes)
    assert "changes/wrong.md" in str(error.value)
