"""Detections that run while the page waits and can be cancelled (FR-UI-02).

Each runs in a thread with an event loop of its own. The results are kept in memory, in every
language of the interface: the user may change it while looking at one (FR-UI-06). The page makes
a project from a result, and nobody needs them after the server stops.

A list of links is a batch (FR-UI-01, ADR-0066): each of its links is a detection like any other,
with an id of its own, and one thread recognizes all of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from typing import Any

from maruvan_core.detect import NotALink, detect_each, detect_in, normalize_url
from maruvan_core.drafts import default_name, draft_texts
from maruvan_core.errors import UsageError
from maruvan_core.events import utc_now
from maruvan_core.ids import new_ulid
from maruvan_core.languages import LANGUAGES, Language
from maruvan_core.linklists import links_of_lines

from .failures import ApiError, NotFound, failure_of
from .models import Detection, Draft, Failure

RUNNING = 4
"""Detections at the same time, a batch as one; each asks its site at the per-host rate anyway."""
KEPT = 50
MAX_LINKS = 500
"""Links of a batch: the page shows all of them, and the results are in memory."""
KEPT_BATCHES = 5
TELL_EVERY = 1.0
"""Seconds between two events of a batch: the page asks for all of it after each."""

Emit = Callable[[str, dict[str, Any]], None]


@dataclass
class _Item:
    detection_id: str
    url: str
    tls_verify: bool
    started_at: str = field(default_factory=utc_now)
    state: str = "running"
    results: dict[str, dict[str, Any]] | None = None
    """The document of the detection by language."""
    error: Failure | None = None
    cancelled: bool = False
    stop: Callable[[], object] | None = None
    line: int | None = None
    """Where the link is in the text of its batch."""
    project_id: str | None = None
    """The last project that was made from it."""


@dataclass
class LinkBatch:
    batch_id: str
    items: list[_Item]
    started_at: str = field(default_factory=utc_now)
    running: bool = True
    cancelled: bool = False
    stop: Callable[[], object] | None = None
    told: float = 0.0


class Detections:
    def __init__(self, emit: Emit) -> None:
        self._emit = emit
        self._lock = threading.Lock()
        self._items: OrderedDict[str, _Item] = OrderedDict()
        self._batches: OrderedDict[str, LinkBatch] = OrderedDict()

    def start(self, url: str, *, language: Language, tls_verify: bool) -> Detection:
        try:
            normalize_url(url)
        except ValueError as exc:
            raise UsageError(f"not a link: {exc}") from None
        item = _Item(f"det_{new_ulid()}", url, tls_verify)
        with self._lock:
            self._check_free()
            self._items[item.detection_id] = item
            while len(self._items) > KEPT:
                old = next(key for key, one in self._items.items() if one.state != "running")
                del self._items[old]
        threading.Thread(
            target=self._work, args=(item,), name="maruvan-detect", daemon=True
        ).start()
        return _document(item, language)

    def get(self, detection_id: str, language: Language) -> Detection:
        return _document(self._item(detection_id), language)

    def result(self, detection_id: str, language: Language) -> dict[str, Any]:
        """The detection document of a finished detection."""
        item = self._item(detection_id)
        if item.results is None:
            raise UsageError(f"detection {detection_id} is {item.state}: it has no result")
        return item.results[language]

    def cancel(self, detection_id: str, language: Language) -> Detection:
        item = self._item(detection_id)
        with self._lock:
            item.cancelled = True
            if item.state == "running":
                item.state = "cancelled"
                if item.stop is not None:
                    item.stop()
        return _document(item, language)

    def saved(self, detection_id: str, project_id: str) -> None:
        """Remember the project that was made from a detection, if that is still kept."""
        with contextlib.suppress(NotFound):
            self._item(detection_id).project_id = project_id

    def start_batch(self, text: str, *, tls_verify: bool) -> LinkBatch:
        """Recognize the links of a text, one in a line, as ``--from-file`` of the commands does:
        without comments, and a link that is there twice once. A line that is no link is a
        detection that failed."""
        links = links_of_lines(text)
        if not links:
            raise UsageError("there is no link in the text")
        if len(links) > MAX_LINKS:
            message = f"{len(links)} links: a list has at most {MAX_LINKS}"
            raise ApiError(422, "too_many_links", message, links=len(links), limit=MAX_LINKS)
        batch = LinkBatch(
            f"bat_{new_ulid()}",
            [_Item(f"det_{new_ulid()}", link.url, tls_verify, line=link.line) for link in links],
        )
        with self._lock:
            self._check_free()
            self._batches[batch.batch_id] = batch
            while len(self._batches) > KEPT_BATCHES:
                old = next(key for key, one in self._batches.items() if not one.running)
                del self._batches[old]
        self._run_batch(batch, batch.items, tls_verify)
        return batch

    def batch(self, batch_id: str) -> LinkBatch:
        with self._lock:
            batch = self._batches.get(batch_id)
        if batch is None:
            raise NotFound(f"no batch {batch_id!r}: paste the links again")
        return batch

    def again(self, batch_id: str, detection_ids: Sequence[str], *, tls_verify: bool) -> LinkBatch:
        """Recognize some links of a batch once more. They keep their ids and places."""
        batch = self.batch(batch_id)
        wanted = set(detection_ids)
        items = [item for item in batch.items if item.detection_id in wanted]
        if len(items) < len(wanted):
            raise NotFound(f"the batch {batch_id} has no such detections")
        with self._lock:
            if batch.running:
                raise ApiError(429, "busy", f"the batch {batch_id} is not ready: wait for it")
            self._check_free()
            batch.running, batch.cancelled = True, False
            for item in items:
                item.state, item.results, item.error = "running", None, None
                item.cancelled, item.tls_verify, item.started_at = False, tls_verify, utc_now()
        self._run_batch(batch, items, tls_verify)
        return batch

    def cancel_batch(self, batch_id: str) -> LinkBatch:
        """Stop a batch. What is recognized already stays."""
        batch = self.batch(batch_id)
        with self._lock:
            batch.cancelled = True
            for item in batch.items:
                if item.state == "running":
                    item.state = "cancelled"
            if batch.stop is not None:
                batch.stop()
        return batch

    def close(self) -> None:
        for batch_id in list(self._batches):
            self.cancel_batch(batch_id)
        for detection_id in list(self._items):
            self.cancel(detection_id, "en")

    def _check_free(self) -> None:
        running = sum(1 for one in self._items.values() if one.state == "running")
        running += sum(1 for one in self._batches.values() if one.running)
        if running >= RUNNING:
            raise ApiError(429, "busy", f"{running} detections run already: wait for one")

    def _item(self, detection_id: str) -> _Item:
        with self._lock:
            item = self._items.get(detection_id) or next(
                (
                    one
                    for batch in self._batches.values()
                    for one in batch.items
                    if one.detection_id == detection_id
                ),
                None,
            )
        if item is None:
            raise NotFound(f"no detection {detection_id!r}: detect the link again")
        return item

    def _run_batch(self, batch: LinkBatch, items: list[_Item], tls_verify: bool) -> None:
        threading.Thread(
            target=self._work_batch,
            args=(batch, items, tls_verify),
            name="maruvan-detect",
            daemon=True,
        ).start()

    def _work_batch(self, batch: LinkBatch, items: list[_Item], tls_verify: bool) -> None:
        def done(place: int, result: dict[str, dict[str, Any]] | Exception) -> None:
            with self._lock:
                item = items[place]
                if item.state == "running":
                    if isinstance(result, Exception):
                        item.error, item.state = _failure(result), "failed"
                    else:
                        item.results, item.state = result, "done"
            if time.monotonic() - batch.told >= TELL_EVERY:
                self._tell(batch)

        problem: Exception | None = None
        try:
            links = [item.url for item in items]
            asyncio.run(
                self._stoppable(batch, detect_each(links, LANGUAGES, done, tls_verify=tls_verify))
            )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            problem = exc
        with self._lock:
            for item in items:
                if item.state == "running":  # the whole batch broke off
                    item.state = "cancelled" if problem is None else "failed"
                    item.error = None if problem is None else _failure(problem)
            batch.running = False
        self._tell(batch)

    def _tell(self, batch: LinkBatch) -> None:
        batch.told = time.monotonic()
        state = "running" if batch.running else "done"
        self._emit("detect.batch", {"batch_id": batch.batch_id, "state": state})

    def _work(self, item: _Item) -> None:
        results: dict[str, dict[str, Any]] | None = None
        error: Failure | None = None
        try:
            results = asyncio.run(
                self._stoppable(item, detect_in(item.url, LANGUAGES, tls_verify=item.tls_verify))
            )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            error = _failure(exc)
        with self._lock:
            item.stop = None
            if item.state == "running":
                item.results, item.error = results, error
                item.state = "done" if results is not None else "failed"
        self._emit("detect.finished", {"detection_id": item.detection_id, "state": item.state})

    async def _stoppable[T](self, what: _Item | LinkBatch, work: Coroutine[Any, Any, T]) -> T:
        """Do the work; ``what.stop`` ends it while it lasts."""
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        assert task is not None
        with self._lock:
            if what.cancelled:
                work.close()
                raise asyncio.CancelledError
            # called under the same lock, so the loop still runs then
            what.stop = lambda: loop.call_soon_threadsafe(task.cancel)
        try:
            return await work
        finally:
            with self._lock:
                what.stop = None


def _failure(exc: Exception) -> Failure:
    wrong = isinstance(exc, ValueError) and not isinstance(exc, NotALink)
    return failure_of(UsageError(str(exc)) if wrong else exc)[1]


def _document(item: _Item, language: Language) -> Detection:
    result = None if item.results is None else item.results[language]
    drafts = {}
    for candidate in (result or {}).get("candidates", []):
        title, description = draft_texts(candidate, language=language)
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
            "result": result,
            "drafts": drafts,
        }
    )
