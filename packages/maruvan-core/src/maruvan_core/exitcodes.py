"""Exit codes shared by the CLI, the MCP server and the wrapped tools.

The numbering matches the common contract of the Ruarxive tools (docs/tools/README.md)
and the error classes of jobs (FR-JOB-07).
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    ERROR = 1
    USAGE = 2
    PARTIAL = 3
    NEEDS_ACCESS = 4
    INVALID = 5
    CONFLICT = 6
    BLOCKED = 7
    UNAVAILABLE = 8


MEANINGS: dict[ExitCode, str] = {
    ExitCode.OK: "Success",
    ExitCode.ERROR: "Runtime error",
    ExitCode.USAGE: (
        "Choice needed or invalid arguments, for example several applicable strategies "
        "without --strategy or --policy, or a large batch without --yes"
    ),
    ExitCode.PARTIAL: "Partial result, see coverage (reindex: captures not indexed, see errors)",
    ExitCode.NEEDS_ACCESS: "Authorization or user input needed",
    ExitCode.INVALID: "Validation failed: project file or verify",
    ExitCode.CONFLICT: (
        "Conflict: the project is already running, the external file differs, the interrupted "
        "capture was begun with other credentials, or another process is changing the search index"
    ),
    ExitCode.BLOCKED: (
        "The source blocks requests or rate limits hard; a resumable capture keeps its "
        "state, run again later to continue"
    ),
    ExitCode.UNAVAILABLE: "The resource is unavailable: deleted, not found, closed or unreachable",
}


def combine(codes: Iterable[int]) -> int:
    """One code for many results: 0 when all passed, the shared code when every failure
    has the same code, otherwise 1 (runs of a folder, batch project creation)."""
    failures = {code for code in codes if code != ExitCode.OK}
    if not failures:
        return int(ExitCode.OK)
    if len(failures) == 1:
        return int(failures.pop())
    return int(ExitCode.ERROR)
