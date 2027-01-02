"""Errors that map to exit codes (``maruvan_core.exitcodes``)."""

from __future__ import annotations

from typing import ClassVar

from .exitcodes import ExitCode


class MaruvanError(Exception):
    exit_code: ClassVar[ExitCode] = ExitCode.ERROR
    error_class: ClassVar[str] = "error"
    """What went wrong, for a program (FR-JOB-07): some classes share an exit code."""
    nothing_saved: bool = True
    """There is nothing to continue. A strategy sets it to ``False`` for an error that came in the
    middle, such as a login that ended or a chat that was deleted: the runner keeps the partial
    capture of a resumable strategy then. Some classes have a default of their own. A capture that
    an earlier run began stays whatever this says, except after a :class:`Blocked`."""


class UsageError(MaruvanError):
    exit_code = ExitCode.USAGE
    error_class = "usage"


class AccessDenied(MaruvanError):
    """A login, a right or something only the user can give is missing."""

    exit_code = ExitCode.NEEDS_ACCESS
    error_class = "access"


class ConflictError(MaruvanError):
    exit_code = ExitCode.CONFLICT
    error_class = "conflict"


class Blocked(MaruvanError):
    """The source refuses to answer this client: a rate limit, a ban, a country (FR-JOB-15).

    Temporary (FR-JOB-07): the runner keeps the partial capture of a resumable strategy.
    A refusal that may depend on the network is made by :func:`maruvan_core.http.refusal`,
    which suggests a proxy.
    """

    nothing_saved: bool = False
    """The source refused the first request: there is no partial capture worth keeping."""
    exit_code = ExitCode.BLOCKED
    error_class = "blocked"


class QuotaExceeded(Blocked):
    """The quota of an API is used up (FR-JOB-15).

    Not a matter of the network, so no proxy is suggested: the quota comes back with time,
    or another key has its own.
    """

    error_class = "quota"


class ConnectionLost(MaruvanError):
    """An answer broke off or did not come in time, also after the retries, or a site
    stopped answering.

    Exit code 1, a temporary network error (FR-JOB-07). The runner keeps the partial capture
    of a resumable strategy, so the same command continues: a download from the received size
    with HTTP ``Range`` (AC-11), a crawl from its queue (FR-CRW-09), a wiki or a bucket from
    what is not saved yet.
    """

    nothing_saved: bool = False
    """No answer came in this run: it adds nothing to continue, see :class:`Unreachable`."""
    exit_code = ExitCode.ERROR
    error_class = "network"


class BrokenOff(ConnectionLost):
    """The server answered, but the body did not come whole. It is the trouble of this answer:
    the host is there."""


class Unavailable(MaruvanError):
    exit_code = ExitCode.UNAVAILABLE
    error_class = "unavailable"


class StorageUnavailable(MaruvanError):
    """The folder of the storage is not there: a disk that is not connected (FR-STO-14).

    Exit code 8 like :class:`Unavailable`, but not a subclass of it, for the same reason as
    :class:`Unreachable`. The runner keeps the partial capture of a resumable strategy.
    """

    exit_code = ExitCode.UNAVAILABLE
    error_class = "storage"


class Unreachable(MaruvanError):
    """The server cannot be reached: DNS, refused connection, TLS handshake (FR-CRW-09).

    Exit code 8 like :class:`Unavailable`, but not a subclass of it: code that takes a
    missing item (HTTP 404) for a deleted one must not take a server that went away for a
    deleted page. Timeouts and dropped connections are temporary network errors:
    :class:`ConnectionLost` (FR-JOB-07).
    """

    nothing_saved: bool = True
    """No answer came in this run. A server that went away later leaves a partial capture that
    the runner keeps, and so does one that an earlier run began."""
    exit_code = ExitCode.UNAVAILABLE
    error_class = "unreachable"


class InternalAddress(MaruvanError):
    """A page of a public site leads to this computer or its network: not asked (FR-CRW-02)."""
