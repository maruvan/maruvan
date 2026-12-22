"""Errors that map to exit codes (``maruvan_core.exitcodes``)."""

from __future__ import annotations

from typing import ClassVar

from .exitcodes import ExitCode


class MaruvanError(Exception):
    exit_code: ClassVar[ExitCode] = ExitCode.ERROR


class UsageError(MaruvanError):
    exit_code = ExitCode.USAGE


class AccessDenied(MaruvanError):
    exit_code = ExitCode.NEEDS_ACCESS


class ConflictError(MaruvanError):
    exit_code = ExitCode.CONFLICT


class Blocked(MaruvanError):
    exit_code = ExitCode.BLOCKED


class ConnectionLost(MaruvanError):
    """A download broke off, or a site stopped answering, and what was received is kept.

    Exit code 1 like other temporary network errors (FR-JOB-07). The runner keeps the
    partial capture of a resumable strategy, so the same command continues: a download
    from the received size with HTTP ``Range`` (AC-11), a crawl from its queue (FR-CRW-09).
    """

    exit_code = ExitCode.ERROR


class Unavailable(MaruvanError):
    exit_code = ExitCode.UNAVAILABLE


class StorageUnavailable(MaruvanError):
    """The folder of the storage is not there: a disk that is not connected (FR-STO-14).

    Exit code 8 like :class:`Unavailable`, but not a subclass of it, for the same reason as
    :class:`Unreachable`. The runner keeps the partial capture of a resumable strategy.
    """

    exit_code = ExitCode.UNAVAILABLE


class Unreachable(MaruvanError):
    """The server cannot be reached: DNS, refused connection, TLS handshake (FR-CRW-09).

    Exit code 8 like :class:`Unavailable`, but not a subclass of it: code that takes a
    missing item (HTTP 404) for a deleted one must not take a server that went away for a
    deleted page. Timeouts and dropped connections stay temporary network errors (FR-JOB-07).
    """

    exit_code = ExitCode.UNAVAILABLE
