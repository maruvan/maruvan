"""The log file of ``maruvan serve`` (NFR-MAINT-07): JSON Lines with levels, in the log folder of
the user, rotated.

It is for the question "what went wrong" after the terminal is closed. What a capture did is in
the journal of its job and in its package, not here, and requests are never logged: the
addresses of saved pages have a secret.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import sys
import threading
from collections.abc import Iterator
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, cast

import platformdirs

from maruvan_core.warc import mask_urls

LOG_ENV = "MARUVAN_LOG_DIR"
LOG_FILE = "serve.log"
MAX_BYTES = 1_000_000
OLDER = 4
"""How many full files stay beside the current one, as ``serve.log.1`` and so on."""


def log_path() -> Path:
    folder = os.environ.get(LOG_ENV)
    base = Path(folder).expanduser() if folder else platformdirs.user_log_path("maruvan", False)
    return base / LOG_FILE


class JsonLines(logging.Formatter):
    """One JSON object per record: ``ts``, ``level``, ``logger``, ``message``, what the caller
    gave as ``extra={"data": {…}}``, and ``traceback`` of an error."""

    def format(self, record: logging.LogRecord) -> str:
        moment = dt.datetime.fromtimestamp(record.created, dt.UTC)
        line: dict[str, Any] = {
            "ts": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        data = getattr(record, "data", None)
        if data:
            line["data"] = data
        if record.exc_info and record.exc_info[0] is not None:
            line["traceback"] = self.formatException(record.exc_info)
        return json.dumps(mask_urls(line), ensure_ascii=False, default=str)


class LogFile(RotatingFileHandler):
    """A log that only its user can read, and that never disturbs the server: a full disk or a
    file that another process holds costs lines of the log, nothing else."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, maxBytes=MAX_BYTES, backupCount=OLDER, encoding="utf-8")
        self.setFormatter(JsonLines())

    def _open(self) -> TextIOWrapper:
        stream = open(  # noqa: SIM115  # the handler closes it
            self.baseFilename,
            self.mode,
            encoding=self.encoding,
            opener=lambda name, flags: os.open(name, flags, 0o600),
        )
        return cast(TextIOWrapper, stream)

    def handleError(self, record: logging.LogRecord) -> None:
        pass


@contextlib.contextmanager
def logging_to_file() -> Iterator[Path | None]:
    """Log what Maruvan says to the file and, from warnings on, to the terminal as before. Gives
    the path, or ``None`` when the file cannot be written: then only the terminal has it."""
    path: Path | None = log_path()
    terminal = logging.StreamHandler()
    terminal.setLevel(logging.WARNING)
    terminal.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    handlers: list[logging.Handler] = [terminal]
    assert path is not None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(LogFile(path))
    except OSError as exc:
        print(f"warning: no log file: {exc}", file=sys.stderr)
        path = None
    root, ours = logging.getLogger(), logging.getLogger("maruvan_cli")
    level, hook = ours.level, threading.excepthook
    for handler in handlers:
        root.addHandler(handler)
    ours.setLevel(logging.INFO)
    threading.excepthook = _thread_failed
    try:
        yield path
    finally:
        threading.excepthook = hook
        ours.setLevel(level)
        for handler in handlers:
            root.removeHandler(handler)
            handler.close()


def _thread_failed(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is None or issubclass(args.exc_type, SystemExit):
        return
    name = args.thread.name if args.thread else "a thread"
    logging.getLogger(__name__).error(
        "%s failed", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback)
    )
