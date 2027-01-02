"""Files that the user dropped on a page of ``maruvan serve`` (FR-UI-14, ADR-0073).

A browser gives a page the content of a file and never its path, so the file is copied. The copy
lies in a folder of its own beside the file of its project, where ``target.path`` names it. It is
there for a capture that was interrupted and goes on. A finished capture has all that the file had,
so the run that finished it deletes the copy.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from .package import delete_tree

DROPPED = ".dropped"
"""Only Maruvan writes there: what the user puts beside a project file is never deleted."""


def dropped_name(value: str) -> str | None:
    """The name of the dropped file that a ``target.path`` leads to, ``""`` for several of them,
    and ``None`` when it is a file of the user."""
    parts = PurePosixPath(value.replace("\\", "/")).parts
    return "/".join(parts[1:]) if parts[:1] == (DROPPED,) else None


def is_used_up(project_dir: Path, value: str) -> bool:
    """Whether a project was made from a dropped file that is imported already."""
    return dropped_name(value) is not None and not (project_dir / value).exists()


def forget_dropped(project_dir: Path, value: str) -> bool:
    """Delete the copy of what a project was made from. A file of the user stays."""
    folder = project_dir / DROPPED
    if dropped_name(value) is None or not folder.is_dir():
        return False
    delete_tree(folder)
    return True
