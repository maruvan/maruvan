"""A list of links as the page shows it (FR-UI-01, ADR-0066): what each link is, how the policies
of ``maruvan project new`` would save it, and the projects that are there already."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from maruvan_core.catalog import Catalog, find_listed, projects_at
from maruvan_core.describe import describe
from maruvan_core.drafts import Policy, choose
from maruvan_core.errors import UsageError
from maruvan_core.languages import Language
from maruvan_core.warc import mask_url

from .detections import LinkBatch
from .models import Batch

Usable = Callable[[dict[str, Any]], bool]

_ONLY_ON_THE_CARD = ("evidence", "attributes")
_ONLY_ON_THE_CARD_OF_A_STRATEGY = ("pros", "cons", "rating")


def batch_document(batch: LinkBatch, catalog: Catalog, language: Language) -> Batch:
    usable = usable_here()
    results = {
        item.detection_id: item.results[language]
        for item in batch.items
        if item.results is not None
    }
    there = projects_at(
        catalog,
        [
            mask_url(candidate["canonical_url"])
            for result in results.values()
            for candidate in result["candidates"]
        ],
    )
    links = []
    for item in batch.items:
        result = results.get(item.detection_id)
        made = item.project_id and find_listed(catalog, item.project_id)
        links.append(
            {
                "detection_id": item.detection_id,
                "url": item.url,
                "line": item.line,
                "state": item.state,
                "error": item.error,
                "result": result and _short(result),
                "choices": result and choices(result, usable),
                "project": made or None,
                "known": {
                    candidate["candidate_id"]: there[address]
                    for candidate in (result or {}).get("candidates", [])
                    if (address := mask_url(candidate["canonical_url"])) in there
                },
            }
        )
    return Batch.model_validate(
        {
            "batch_id": batch.batch_id,
            "state": "running" if batch.running else "done",
            "started_at": batch.started_at,
            "links": links,
        }
    )


def usable_here() -> Usable:
    """Whether the interface can save with a strategy now: it asks for no login, and the tools
    that the strategy needs are installed."""
    away = {one["id"] for one in describe()["strategies"] if not one["available"]}

    def usable(offer: dict[str, Any]) -> bool:
        needs = offer.get("requires") or []
        login = any(need.startswith("credential") for need in needs)
        return not login and offer["strategy_id"] not in away

    return usable


def choices(detection: dict[str, Any], usable: Usable) -> dict[str, Any]:
    """What the policies choose for a link. ``recommended`` stays with the first thing that was
    found, as the commands do: a video that needs a tool is not saved as a web page instead."""
    candidates = [_only(candidate, usable) for candidate in detection["candidates"]]
    first = next((c for c in detection["candidates"] if c["strategies"]), None)
    main = [] if first is None else [candidates[detection["candidates"].index(first)]]
    return {
        "recommended": _chosen({**detection, "candidates": main}, "recommended"),
        "warc_only": _chosen({**detection, "candidates": candidates}, "warc-only"),
    }


def _only(candidate: dict[str, Any], usable: Usable) -> dict[str, Any]:
    """The candidate with the strategies that work here, the best of them recommended."""
    offers = [offer for offer in candidate["strategies"] if usable(offer)]
    return {
        **candidate,
        "strategies": [{**offer, "recommended": offer is offers[0]} for offer in offers],
    }


def _chosen(detection: dict[str, Any], policy: Policy) -> dict[str, Any] | None:
    try:
        choice = choose(detection, policy=policy)
    except UsageError:  # nothing that the policy takes
        return None
    return {
        "candidate_id": choice.candidate["candidate_id"],
        "strategy_id": choice.strategy_id,
        "options": choice.options,
    }


def _short(detection: dict[str, Any]) -> dict[str, Any]:
    return {
        **detection,
        "candidates": [
            {
                **_without(candidate, _ONLY_ON_THE_CARD),
                "strategies": [
                    _without(offer, _ONLY_ON_THE_CARD_OF_A_STRATEGY)
                    for offer in candidate["strategies"]
                ],
            }
            for candidate in detection["candidates"]
        ],
    }


def _without(document: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key not in names}
