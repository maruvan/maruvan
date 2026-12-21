"""The ``limits`` section of a project, for every strategy (FR-JOB-16).

A strategy has its own size options; the ``limits`` section names them once for any
strategy. ``limits.max_items`` becomes the ``max_pages``, ``max_files`` or ``max_messages``
of the strategy, ``limits.max_bytes`` its ``max_total_bytes`` or ``max_bytes``, and
``limits.max_duration`` its ``max_duration``. A limit replaces the default of the option;
when ``strategy.options`` also sets the option, the stricter of the two applies. A limit the
strategy has no option for is not applied, and validation says so.

A capture stopped by one of these limits ends as ``partial``, and its job waits for the
user as ``awaiting_input``: raise the limit and resume it (FR-JOB-16).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from .errors import UsageError
from .units import parse_duration

LIMIT_OPTIONS: dict[str, tuple[str, ...]] = {
    "max_items": ("max_pages", "max_files", "max_messages"),
    "max_bytes": ("max_total_bytes", "max_bytes"),
    "max_duration": ("max_duration",),
}
"""Each limit of the section and the options of a strategy it becomes, the first found."""


@dataclass(frozen=True)
class AppliedLimits:
    options: BaseModel
    applied: dict[str, str] = field(default_factory=dict)
    """Limit of the section to the option of the strategy that it became."""
    skipped: tuple[str, ...] = ()
    """Limits the strategy has no option for."""


def option_for(options_model: type[BaseModel], limit: str) -> str | None:
    """The option of a strategy that ``limit`` becomes, or ``None``."""
    fields = options_model.model_fields
    return next((name for name in LIMIT_OPTIONS.get(limit, ()) if name in fields), None)


def skipped_limits(options_model: type[BaseModel], limits: Mapping[str, Any] | None) -> list[str]:
    """Limits set in the section that the strategy has no option for."""
    return [
        key
        for key in LIMIT_OPTIONS
        if (limits or {}).get(key) is not None and option_for(options_model, key) is None
    ]


def apply_limits(
    options_model: type[BaseModel],
    options: BaseModel,
    limits: Mapping[str, Any] | None,
    strategy_id: str = "",
) -> AppliedLimits:
    """The options of a strategy with the ``limits`` section of the project applied."""
    if not limits:
        return AppliedLimits(options)
    values = options.model_dump()
    explicit = options.model_fields_set
    applied: dict[str, str] = {}
    for key in LIMIT_OPTIONS:
        raw = limits.get(key)
        name = option_for(options_model, key)
        if raw is None or name is None:
            continue
        value = _weeks_to_days(raw) if key == "max_duration" else raw
        try:
            limit = getattr(options_model.model_validate({**values, name: value}), name)
        except ValidationError as exc:
            message = exc.errors()[0].get("msg", "invalid value")
            raise UsageError(
                f"limits.{key}={raw!r} cannot be the {name} of strategy {strategy_id}: {message}"
            ) from None
        current = values.get(name)
        if name in explicit and current is not None and _measure(current) <= _measure(limit):
            applied[key] = name  # strategy.options is stricter: it stays
            continue
        values[name] = limit
        applied[key] = name
    return AppliedLimits(
        options_model.model_validate(values),
        applied,
        tuple(skipped_limits(options_model, limits)),
    )


def _weeks_to_days(value: Any) -> Any:
    """``2w`` as ``14d``: the options of strategies take s, m, h and d."""
    if isinstance(value, str) and value.endswith("w") and value[:-1].isdigit():
        return f"{int(value[:-1]) * 7}d"
    return value


def _measure(value: Any) -> float:
    if isinstance(value, str):
        return parse_duration(value)
    return float(value)
