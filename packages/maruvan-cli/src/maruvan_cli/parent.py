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

STOP_ON_STDIN_EOF = "MARUVAN_STOP_ON_STDIN_EOF"
"""Set to ``1`` by the MCP server for the runs it starts; nobody else sets it."""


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
    if sys.platform == "win32":
        signal.raise_signal(signal.SIGTERM)
    else:
        # to the main thread: a signal raised here would not wake its event loop
        main = threading.main_thread().ident
        assert main is not None
        signal.pthread_kill(main, signal.SIGTERM)
