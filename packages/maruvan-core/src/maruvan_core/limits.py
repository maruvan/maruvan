"""The ``limits`` section of a project, for every strategy (FR-JOB-16).

A strategy has its own size options; the ``limits`` section names them once for any
strategy. ``limits.max_items`` becomes the ``max_pages``, ``max_files`` or ``max_messages``
of the strategy, ``limits.max_bytes`` its ``max_total_bytes`` or ``max_bytes``, and
``limits.max_duration`` its ``max_duration``. A limit replaces the default of the option;
when ``strategy.options`` also sets the option, the stricter of the two applies. A limit the
strategy has no option for is not applied, and validation says so.

A capture stopped by one of these limits ends as ``partial``, and its job waits for the
user as ``awaiting_input``: raise the limit and resume it (FR-JOB-16). ``raise_limit`` writes
the new limit into the text of a project file.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML

from .errors import UsageError
from .units import parse_duration

LIMIT_OPTIONS: dict[str, tuple[str, ...]] = {
    "max_items": ("max_pages", "max_files", "max_messages"),
    "max_bytes": ("max_total_bytes", "max_bytes"),
    "max_duration": ("max_duration",),
}
"""Each limit of the section and the options of a strategy it becomes, the first found."""
LimitKind = Literal["count", "bytes", "duration"]
_KINDS: dict[str, LimitKind] = {
    "max_items": "count",
    "max_bytes": "bytes",
    "max_duration": "duration",
}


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


def kind_of(option: str) -> LimitKind | None:
    """What an option limits, or ``None`` when no limit of the section becomes it."""
    return next((_KINDS[key] for key, names in LIMIT_OPTIONS.items() if option in names), None)


def limit_value(options_model: type[BaseModel], data: Mapping[str, Any], option: str) -> Any:
    """The limit ``option`` that a capture of the project ``data`` would run with now."""
    given = options_model.model_validate((data.get("strategy") or {}).get("options") or {})
    applied = apply_limits(options_model, given, data.get("limits"))
    return applied.options.model_dump(mode="json").get(option)


def raise_limit(text: str, options_model: type[BaseModel], option: str, value: int | str) -> str:
    """The text of a project file with a higher limit ``option``, for a capture that stopped at
    it (FR-JOB-16). Both places that set the limit get the new value. A strategy that can go on
    from a finished partial capture is told to, so what was saved is not downloaded again
    (FR-JOB-08)."""
    kind = kind_of(option)
    if kind is None or option not in options_model.model_fields:
        raise UsageError(f"{option} is not a limit of this strategy")
    as_json = text.lstrip().startswith("{")
    yaml = YAML(typ="rt")
    yaml.width = 4096
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    data = json.loads(text) if as_json else yaml.load(text)
    options = data["strategy"].get("options")
    if options is None:
        options = data["strategy"]["options"] = {}
    try:
        current = limit_value(options_model, data, option)
        wanted = getattr(options_model.model_validate({**options, option: value}), option)
    except ValidationError as exc:
        message = exc.errors()[0].get("msg", "invalid value")
        raise UsageError(f"{option} cannot be {value!r}: {message}") from None
    if wanted is None or (current is not None and _measure(wanted) <= _measure(current)):
        raise UsageError(f"{option} is {current} now: the new limit must be higher")
    options[option] = value
    section = data.get("limits") or {}
    for key in LIMIT_OPTIONS:
        if section.get(key) is not None and option_for(options_model, key) == option:
            section[key] = f"{wanted}B" if kind == "bytes" else value
    if "continue_partial" in options_model.model_fields:
        options["continue_partial"] = True
    if as_json:
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    buffer = io.StringIO()
    yaml.dump(data, buffer)
    return buffer.getvalue()


def _weeks_to_days(value: Any) -> Any:
    """``2w`` as ``14d``: the options of strategies take s, m, h and d."""
    if isinstance(value, str) and value.endswith("w") and value[:-1].isdigit():
        return f"{int(value[:-1]) * 7}d"
    return value


def _measure(value: Any) -> float:
    if isinstance(value, str):
        return parse_duration(value)
    return float(value)
