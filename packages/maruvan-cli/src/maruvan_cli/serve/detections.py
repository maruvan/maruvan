"""Detections that run while the page waits and can be cancelled (FR-UI-02).

Each runs in a thread with an event loop of its own. The results are kept in memory: the page
makes a project from one, and nobody needs them after the server stops.
"""

from __future__ import annotations

import asyncio
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from maruvan_core.detect import detect, normalize_url
from maruvan_core.drafts import default_name, draft_texts
from maruvan_core.errors import UsageError
from maruvan_core.events import utc_now
from maruvan_core.ids import new_ulid

from .failures import ApiError, NotFound, failure_of
from .models import Detection, Draft, Failure, Language

RUNNING = 4
"""Detections at the same time; each asks its site at the per-host rate anyway."""
KEPT = 50

Emit = Callable[[str, dict[str, Any]], None]


@dataclass
class _Item:
    detection_id: str
    url: str
    language: Language
    tls_verify: bool
    started_at: str = field(default_factory=utc_now)
    state: str = "running"
    result: dict[str, Any] | None = None
    error: Failure | None = None
    cancelled: bool = False
    stop: Callable[[], object] | None = None


class Detections:
    def __init__(self, emit: Emit) -> None:
        self._emit = emit
        self._lock = threading.Lock()
        self._items: OrderedDict[str, _Item] = OrderedDict()

    def start(self, url: str, *, language: Language, tls_verify: bool) -> Detection:
        try:
            normalize_url(url)
        except ValueError as exc:
            raise UsageError(f"not a link: {exc}") from None
        item = _Item(f"det_{new_ulid()}", url, language, tls_verify)
        with self._lock:
            running = sum(1 for one in self._items.values() if one.state == "running")
            if running >= RUNNING:
                raise ApiError(429, "busy", f"{running} detections run already: wait for one")
            self._items[item.detection_id] = item
            while len(self._items) > KEPT:
                old = next(key for key, one in self._items.items() if one.state != "running")
                del self._items[old]
        threading.Thread(
            target=self._work, args=(item,), name="maruvan-detect", daemon=True
        ).start()
        return _document(item)

    def get(self, detection_id: str) -> Detection:
        return _document(self._item(detection_id))

    def result(self, detection_id: str) -> dict[str, Any]:
        """The detection document of a finished detection."""
        item = self._item(detection_id)
        if item.result is None:
            raise UsageError(f"detection {detection_id} is {item.state}: it has no result")
        return item.result

    def cancel(self, detection_id: str) -> Detection:
        item = self._item(detection_id)
        with self._lock:
            item.cancelled = True
            if item.state == "running":
                item.state = "cancelled"
                if item.stop is not None:
                    item.stop()
        return _document(item)

    def close(self) -> None:
        for detection_id in list(self._items):
            self.cancel(detection_id)

    def _item(self, detection_id: str) -> _Item:
        with self._lock:
            item = self._items.get(detection_id)
        if item is None:
            raise NotFound(f"no detection {detection_id!r}: detect the link again")
        return item

    def _work(self, item: _Item) -> None:
        result: dict[str, Any] | None = None
        error: Failure | None = None
        try:
            result = asyncio.run(self._detect(item))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            error = failure_of(UsageError(str(exc)) if isinstance(exc, ValueError) else exc)[1]
        with self._lock:
            item.stop = None
            if item.state == "running":
                item.result, item.error = result, error
                item.state = "done" if result is not None else "failed"
        self._emit("detect.finished", {"detection_id": item.detection_id, "state": item.state})

    async def _detect(self, item: _Item) -> dict[str, Any]:
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        assert task is not None
        with self._lock:
            if item.cancelled:
                raise asyncio.CancelledError
            # called under the same lock, so the loop still runs then
            item.stop = lambda: loop.call_soon_threadsafe(task.cancel)
        try:
            return await detect(item.url, language=item.language, tls_verify=item.tls_verify)
        finally:
            with self._lock:
                item.stop = None


def _document(item: _Item) -> Detection:
    drafts = {}
    for candidate in (item.result or {}).get("candidates", []):
        title, description = draft_texts(candidate, language=item.language)
        drafts[candidate["candidate_id"]] = Draft(
            name=default_name(candidate, None), title=title, description=description
        )
    return Detection.model_validate(
        {
            "detection_id": item.detection_id,
            "url": item.url,
            "state": item.state,
            "started_at": item.started_at,
            "error": item.error,
            "result": item.result,
            "drafts": drafts,
        }
    )
