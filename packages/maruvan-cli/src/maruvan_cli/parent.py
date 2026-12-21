"""A run started by the MCP server stops when the server is gone (ADR-0028).

The server starts each capture with a pipe on its stdin that it never writes to. When the
server ends in any way (killed, crashed, the client killed it), the system closes the
pipe and the run sees end of file: it stops as on SIGTERM and keeps a resumable capture,
instead of downloading on for nobody and holding the project's lock.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import threading
import time

STOP_ON_STDIN_EOF = "MARUVAN_STOP_ON_STDIN_EOF"
"""Set to ``1`` by the MCP server for the runs it starts; nobody else sets it."""
JOB_ID = "MARUVAN_JOB_ID"
"""The id the MCP server gave the job of a run it starts: the job in the catalog gets the
same id (ADR-0032). Read once, so the children of the run do not inherit it. Set by
``maruvan worker`` too, with :data:`JOB_OWNER`, for the queued job the run carries out."""
JOB_OWNER = "MARUVAN_JOB_OWNER"
"""The worker that took the queued job :data:`JOB_ID` (``maruvan worker``, ADR-0032)."""
STOP_GRACE = 60.0
"""Seconds the run gets to stop cleanly after the end of stdin before it is ended."""
INTERRUPTED = 130


def stop_when_stdin_closes() -> bool:
    """Watch stdin in a daemon thread when the MCP server asked for it; True if it did."""
    # children of the run (tools, a browser) must not inherit the request
    if os.environ.pop(STOP_ON_STDIN_EOF, None) != "1":
        return False
    threading.Thread(target=_watch, name="maruvan-stdin-eof", daemon=True).start()
    return True


def _watch() -> None:
    try:
        # the raw descriptor: a buffered sys.stdin read would hold a lock at interpreter exit
        while os.read(0, 65536):
            pass
    except OSError:
        return  # no stdin to watch: nothing says the server is gone
    # nobody reads the output any more: the clean stop must not fail on a closed pipe
    devnull = os.open(os.devnull, os.O_WRONLY)
    with contextlib.suppress(OSError):
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
    stop_main()
    time.sleep(STOP_GRACE)
    # the main thread has not stopped: a blocking call the signal does not wake (on
    # Windows), or a stop that hangs. End here: the partial capture stays, and the next
    # run repairs the tail of its WARC and continues
    os._exit(INTERRUPTED)


def job_id_from_environment() -> str | None:
    """The job id the MCP server chose for this run, taken out of the environment."""
    return os.environ.pop(JOB_ID, None) or None


def job_owner_from_environment() -> str | None:
    """The worker that took the queued job of this run, taken out of the environment."""
    return os.environ.pop(JOB_OWNER, None) or None


def stop_main() -> None:
    """Stop the run in the main thread as SIGTERM does, from any thread: used for the end of
    stdin and for a cancel through the catalog (``maruvan jobs cancel``, ADR-0032)."""
    if sys.platform == "win32":
        signal.raise_signal(signal.SIGTERM)
    else:
        # to the main thread: a signal raised here would not wake its event loop
        main = threading.main_thread().ident
        assert main is not None
        signal.pthread_kill(main, signal.SIGTERM)
