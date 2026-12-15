"""Progress and job events (schema ``event``)."""

from __future__ import annotations

import datetime as dt
import json
import sys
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
        self._taps: list[Sink] = []
        self.job_id = job_id
        self.project: str | None = None

    @contextmanager
    def tapped(self, sink: Sink) -> Iterator[None]:
        """Pass every event to ``sink`` too while the block runs, even without a sink of
        the emitter (the job log of a capture, FR-JOB-10)."""
        self._taps.append(sink)
        try:
            yield
        finally:
            self._taps.remove(sink)

    def emit(self, event: str, **fields: Any) -> None:
        if self._sink is None and not self._taps:
            return
        record: dict[str, Any] = {"ts": utc_now(), "event": event}
        if self.job_id is not None:
            record["job_id"] = self.job_id
        if self.project is not None:
            record["project"] = self.project
        record.update({key: value for key, value in fields.items() if value is not None})
        if self._sink is not None:
            self._sink(record)
        for tap in tuple(self._taps):
            tap(dict(record))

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

    def finished(self, exit_code: int, state: str, message: str | None = None) -> None:
        self.emit("finished", exit_code=exit_code, state=state, message=message)
