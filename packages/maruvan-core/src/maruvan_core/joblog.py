"""The job log of a capture (FR-JOB-10): the events of its runs as JSON Lines in the package.

The runner taps its event stream from the start of a run. Events that come before the
package opens (validation, registration, the choice of the strategy) wait in memory and
are written first. The log is closed before the package is sealed, so the bag manifests
cover it; a partial capture kept for a resume gets the error that stopped it too, and
the next run appends to the same file.

What goes in: every event except debug messages, which come per request and would make
the log as large as the crawl. Progress is thinned to one event per phase every
:data:`PROGRESS_EVERY` seconds, and the last event of a phase is always kept. Secret URL
parameters and URL passwords, the capture folder and the home folder are masked, as in
the logs of external tools (FR-REC-02).
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from .tools import LogMasker
from .warc import mask_urls

JOB_LOG = "logs/maruvan.jsonl"
"""The job log, relative to ``data/``."""
JOB_LOG_MIME = "application/jsonl"
PROGRESS_EVERY = 10.0
"""Seconds between the progress events of one phase that the log keeps."""
_BUFFER_LIMIT = 1000


class JobLog:
    """A sink for :meth:`Emitter.tapped` that writes the job log of one run."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buffer: list[dict[str, Any]] = []
        self._file: IO[str] | None = None
        self._path: Path | None = None
        self._masker: LogMasker | None = None
        self._closed = False
        self._last: dict[str, float] = {}
        self._held: dict[str, dict[str, Any]] = {}

    def __call__(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._closed:
                return  # the package is sealed or gone
            kind = event.get("event")
            if kind == "log" and event.get("level") == "debug":
                return
            if kind == "progress":
                phase = str(event.get("phase") or "")
                self._release(lambda held: held != phase)  # the other phases are over
                now = self._clock()
                last = self._last.get(phase)
                if last is not None and now - last < PROGRESS_EVERY:
                    self._held[phase] = event
                    return
                self._last[phase] = now
                self._held.pop(phase, None)
            self._write(event)

    def open(self, path: Path, capture: Path) -> None:
        """Start writing to ``path`` (appending on a resume), the waiting events first."""
        with self._lock:
            if self._closed or self._file is not None:
                return
            self._masker = LogMasker((), capture)
            self._path = path
            self._file = path.open("a", encoding="utf-8")
            waiting, self._buffer = self._buffer, []
            for event in waiting:
                self._write(event)

    def close(self) -> None:
        """Write the last progress of each phase and close; later events are dropped."""
        with self._lock:
            if self._closed:
                return
            self._release(lambda _: True)
            self._closed = True
            self._buffer = []
            if self._file is not None:
                try:
                    self._file.close()
                except OSError:
                    if not self._gone():
                        raise
                self._file = None

    def _release(self, which: Callable[[str], bool]) -> None:
        for phase in [p for p in self._held if which(p)]:
            self._write(self._held.pop(phase))

    def _write(self, event: dict[str, Any]) -> None:
        if self._file is None:
            if len(self._buffer) < _BUFFER_LIMIT:
                self._buffer.append(event)
            return
        assert self._masker is not None
        record = _mask(mask_urls(event), self._masker)
        try:
            self._file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self._file.flush()
        except OSError:
            if not self._gone():
                raise

    def _gone(self) -> bool:
        """The disk of the package went away (FR-STO-14): the run stops for that reason, not
        because its log cannot be written."""
        return self._path is not None and not os.path.exists(self._path)


def _mask(value: Any, masker: LogMasker) -> Any:
    if isinstance(value, str):
        return masker(value)
    if isinstance(value, dict):
        return {key: _mask(item, masker) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_mask(item, masker) for item in value]
    return value
