"""What the captures of a project together say of its objects, for the interface (FR-VER-06,
FR-VIEW-24): marks for what a viewer shows, the versions of one object, and what a project did not
have any more at the time of a capture.

These are the documents of ``maruvan captures history`` and ``maruvan captures state``
(:mod:`maruvan_core.timeline`) as a page may get them, in the way of :mod:`.differences`. The marks
of a page of messages or files come from the history alone; a package is read only for the versions
that somebody asks for.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from maruvan_core.errors import UsageError
from maruvan_core.opened import date_text, web_address
from maruvan_core.storage import Storage
from maruvan_core.timeline import object_history, object_marks, project_state, project_timeline

from .differences import TEXT_CHARS, refusals, shorten
from .failures import NotFound
from .models import (
    CaptureState,
    Marks,
    MarksRequest,
    ObjectHistory,
    ObjectQuery,
    StateQuery,
    Timeline,
)


class Histories:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def marks(self, project: Path, body: MarksRequest) -> Marks:
        keys = [(one.kind, one.native_id) for one in body.objects]
        found = object_marks(self.storage, project, keys)
        return Marks.model_validate({"marks": [found.get(key) for key in keys]})

    def history(self, project: Path, query: ObjectQuery) -> ObjectHistory:
        try:
            found = object_history(
                self.storage, project, query.native_id, kind=query.kind, texts=True
            )
        except UsageError as exc:
            raise NotFound(str(exc)) from None
        left = TEXT_CHARS
        events = []
        for event in reversed(found["events"]):  # the newest first, as the captures are listed
            places, cut = shorten(event.get("places", []), left)
            left -= sum(len(run["text"]) for place in places for run in place)
            events.append({**event, "places": places, "cut": cut})
        return ObjectHistory.model_validate(
            {**_shown(found["object"]), "events": events, "damaged": len(found["errors"])}
        )

    def timeline(self, project: Path) -> Timeline:
        found = project_timeline(self.storage, project)
        return Timeline.model_validate({**found, "damaged": len(found["errors"])})

    def state(self, capture: Path, query: StateQuery) -> CaptureState:
        with refusals():
            found = project_state(
                self.storage,
                capture.parent.parent,
                str(capture),
                state=query.state,
                kind=query.kind,
                limit=query.limit,
                cursor=query.cursor,
            )
        return CaptureState.model_validate(
            {
                **found,
                "items": [_shown(item) for item in found["items"]],
                "damaged": len(found["errors"]),
            }
        )


def _shown(item: dict[str, Any]) -> dict[str, Any]:
    return {**item, "url": web_address(item["url"]), "created_at": date_text(item["created_at"])}
