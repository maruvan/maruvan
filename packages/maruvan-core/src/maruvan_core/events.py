"""Progress and job events (schema ``event``)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import IO, Any

from .warc import mask_urls

Sink = Callable[[dict[str, Any]], None]


def utc_now() -> str:
    """Current UTC time as ``YYYY-MM-DDTHH:MM:SSZ``."""
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_lines_sink(stream: IO[str] | None = None) -> Sink:
    """Write each event as one JSON line, by default to stderr."""

    def sink(event: dict[str, Any]) -> None:
        out = stream if stream is not None else sys.stderr
        # secret URL parameters never reach the event stream (FR-AUTH-04)
        out.write(json.dumps(mask_urls(event), ensure_ascii=False) + "\n")
        out.flush()

    return sink


class Emitter:
    """Builds events and passes them to a sink. Without a sink, events are dropped."""

    def __init__(self, sink: Sink | None = None, *, job_id: str | None = None) -> None:
        self._sink = sink
        self._listeners: list[Sink] = []
        self.job_id = job_id
        self.project: str | None = None

    def listen(self, sink: Sink) -> Callable[[], None]:
        """Pass every event to ``sink`` too, even without a sink of the emitter, such as the
        job record of the catalog; returns the function that stops it."""
        self._listeners.append(sink)

        def stop() -> None:
            if sink in self._listeners:
                self._listeners.remove(sink)

        return stop

    @contextmanager
    def tapped(self, sink: Sink) -> Iterator[None]:
        """:meth:`listen` while the block runs (the job log of a capture, FR-JOB-10)."""
        stop = self.listen(sink)
        try:
            yield
        finally:
            stop()

    def emit(self, event: str, **fields: Any) -> None:
        if self._sink is None and not self._listeners:
            return
        record: dict[str, Any] = {"ts": utc_now(), "event": event}
        if self.job_id is not None:
            record["job_id"] = self.job_id
        if self.project is not None:
            record["project"] = self.project
        record.update({key: value for key, value in fields.items() if value is not None})
        if self._sink is not None:
            self._sink(record)
        for listener in tuple(self._listeners):
            listener(dict(record))

    def progress(
        self,
        phase: str,
        *,
        done: int | None = None,
        total: int | None = None,
        bytes_: int | None = None,
        current: str | None = None,
        message: str | None = None,
    ) -> None:
        self.emit(
            "progress",
            phase=phase,
            done=done,
            total=total,
            bytes=bytes_,
            current=current,
            message=message,
            level="info",
        )

    def warning(self, message: str) -> None:
        self.emit("warning", level="warning", message=message)

    def error(self, message: str) -> None:
        self.emit("error", level="error", message=message)

    def wait(self, seconds: float, message: str) -> None:
        self.emit("wait", level="info", seconds=seconds, message=message)

    def state(self, state: str) -> None:
        self.emit("state", state=state)

    def finished(
        self,
        exit_code: int,
        state: str,
        message: str | None = None,
        *,
        error_class: str | None = None,
    ) -> None:
        data = {"error_class": error_class} if error_class is not None else None
        self.emit("finished", exit_code=exit_code, state=state, message=message, data=data)


PROGRESS_EVERY = 2.0
"""A capture that runs reports progress at least this often, in seconds (FR-STR-17)."""
_PROGRESS_FIELDS = ("phase", "done", "total", "bytes", "current", "message")


class ProgressKeeper:
    """Repeats the last progress of a capture while its strategy reports nothing (FR-STR-17).

    Tapped into the events of a run, it notes each progress event; when none came for
    :data:`PROGRESS_EVERY` seconds, it emits the last one again (``data.repeat``), so a
    progress line, the job record and an agent see that the capture still runs, with its
    elapsed time. A pause (a ``wait`` event for its seconds, the state ``waiting`` until
    ``running``) is quiet: it is not activity.
    """

    def __init__(
        self,
        events: Emitter,
        *,
        every: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.events = events
        self.every = PROGRESS_EVERY if every is None else every
        self._clock = clock
        self._last: dict[str, Any] = {"phase": None}
        self._last_at = clock()
        self._quiet_until = 0.0
        self.repeated = 0

    def __call__(self, record: dict[str, Any]) -> None:
        now = self._clock()
        kind = record.get("event")
        if kind == "progress":
            if not (record.get("data") or {}).get("repeat"):
                self._last = {k: record.get(k) for k in _PROGRESS_FIELDS}
            self._last_at = now
        elif kind == "wait":
            self._quiet_until = now + float(record.get("seconds") or 0)
            self._last_at = now
        elif kind == "state":
            self._quiet_until = math.inf if record.get("state") == "waiting" else 0.0
            self._last_at = now

    async def run(self) -> None:
        """Watch until cancelled; check a few times per interval."""
        while True:
            await asyncio.sleep(self.every / 4)
            now = self._clock()
            if now < self._quiet_until or now - self._last_at < self.every:
                continue
            self.repeated += 1
            fields = {k: v for k, v in self._last.items() if v is not None}
            self.events.emit("progress", level="info", data={"repeat": True}, **fields)
