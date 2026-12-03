"""Human-readable output for the terminal: events, progress line, Python logging.

Everything goes to stderr, so stdout keeps only results (``--json`` documents, plans).
"""

from __future__ import annotations

import logging
import math
import shutil
import sys
import time
from collections.abc import Callable
from typing import IO, Any

from maruvan_core.warc import mask_urls_in_text

QUIET = -1
"""Only errors."""
NORMAL = 0
"""Milestones, warnings, errors and a progress line."""
VERBOSE = 1
"""Also every saved URL, short waits and other details."""
DEBUG = 2
"""Also Python logging (HTTP requests) and tracebacks."""

CLEAR_LINE = "\r\x1b[K"


def human_bytes(size: int | float) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1000:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def human_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m{secs:02d}s"
    return f"{secs}s"


class Console:
    """Event sink for people.

    On a terminal the progress line is redrawn in place and other lines are printed above it.
    Without a terminal (a log file, CI) a progress line is printed every ``interval`` seconds.
    """

    def __init__(
        self,
        stream: IO[str] | None = None,
        *,
        verbosity: int = NORMAL,
        tty: bool | None = None,
        interval: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.stream = stream if stream is not None else sys.stderr
        self.verbosity = verbosity
        self.tty = _isatty(self.stream) if tty is None else tty
        self.interval = interval if interval is not None else (0.25 if self.tty else 15.0)
        self.clock = clock
        self.started = clock()
        self._last_progress = -math.inf
        self._status = ""

    # --- sink -----------------------------------------------------------------------------

    def __call__(self, event: dict[str, Any]) -> None:
        if event.get("event") == "progress":
            self._progress(event)
            return
        line = self.format(event)
        if line is not None:
            self.print(line)

    def format(self, event: dict[str, Any]) -> str | None:
        """The line to print for an event, or None to skip it at this verbosity."""
        kind = event.get("event")
        message = event.get("message") or ""
        if kind == "error":
            return f"error: {message}"
        if self.verbosity < NORMAL:
            return None
        if kind == "warning":
            return f"warning: {message}"
        if kind == "log":
            if event.get("level") == "debug" and self.verbosity < VERBOSE:
                return None
            return str(message)
        if kind == "wait":
            seconds = float(event.get("seconds") or 0)
            if seconds < 5 and self.verbosity < VERBOSE:
                return None
            return f"waiting {seconds:g} s: {message}"
        if kind in ("blocked", "awaiting_input"):
            return f"{str(kind).replace('_', ' ')}: {message}"
        if kind == "state" and self.verbosity >= DEBUG:
            return f"state: {event.get('state')}"
        return None

    # --- output ---------------------------------------------------------------------------

    def print(self, line: str) -> None:
        """Print a line above the progress line.

        Secret URL parameters are masked here, so no event, log record or message reaches
        the terminal or a log file with a key in it (FR-AUTH-04, FR-REC-02).
        """
        line = mask_urls_in_text(line)
        if self._status:
            self.stream.write(CLEAR_LINE)
        self.stream.write(line + "\n")
        if self._status:
            self.stream.write(self._status)
        self.stream.flush()

    def close(self) -> None:
        """Remove the progress line before the final result is printed."""
        if self._status:
            self.stream.write(CLEAR_LINE)
            self.stream.flush()
            self._status = ""

    def elapsed(self) -> float:
        return self.clock() - self.started

    def _progress(self, event: dict[str, Any]) -> None:
        if self.verbosity < NORMAL:
            return
        now = self.clock()
        if now - self._last_progress < self.interval:
            return
        self._last_progress = now
        text = self.progress_text(event)
        if not self.tty:
            self.print(text)
            return
        width = max(20, shutil.get_terminal_size((100, 20)).columns - 1)
        if len(text) > width:
            text = text[: width - 1] + "…"
        self._status = text
        self.stream.write(CLEAR_LINE + text)
        self.stream.flush()

    def progress_text(self, event: dict[str, Any]) -> str:
        parts = []
        done, total = event.get("done"), event.get("total")
        if done is not None:
            unit = " pages" if event.get("phase") == "crawl" else ""
            parts.append(f"{done}/{total}{unit}" if total else f"{done}{unit}")
        if event.get("bytes") is not None:
            parts.append(human_bytes(event["bytes"]))
        text = f"[{human_duration(self.elapsed())}] {event.get('phase') or 'progress'}"
        if parts:
            text += ": " + ", ".join(parts)
        if event.get("current"):
            text += f" — {mask_urls_in_text(str(event['current']))}"
        return text


class ConsoleLogHandler(logging.Handler):
    """Python logging through the console, so log lines do not break the progress line."""

    def __init__(self, console: Console) -> None:
        super().__init__()
        self.console = console
        self.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.console.print(self.format(record))
        except Exception:
            self.handleError(record)


def configure_logging(console: Console) -> None:
    """Send Python logging to the console: everything with --debug, warnings otherwise."""
    reset_logging()
    root = logging.getLogger()
    root.addHandler(ConsoleLogHandler(console))
    debug = console.verbosity >= DEBUG
    root.setLevel(logging.DEBUG if debug else logging.WARNING)
    # connection-level details of httpcore are noise even when debugging a crawl
    logging.getLogger("httpcore").setLevel(logging.INFO if debug else logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.INFO if debug else logging.WARNING)


def reset_logging() -> None:
    """Remove the console handler (the console stream may be closed after the command)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, ConsoleLogHandler):
            root.removeHandler(handler)


def _isatty(stream: IO[str]) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False
