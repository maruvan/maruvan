"""The strategy choice card in the terminal (FR-CLI-12).

When several strategies can save a resource and neither ``--strategy`` nor a policy picks
one, ``maruvan project new`` in a terminal shows what the choice card of the interface
shows: the resource, its size, and each strategy with its pros, cons, warnings and needs,
the recommended one marked. The user answers with a number. Without a terminal the
command never asks (FR-CLI-02).
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from typing import Any

import click

from maruvan_core.plugin_api import Strategy

from .console import human_bytes, human_duration

SKIP = ("q", "s", "skip", "quit")


def can_ask() -> bool:
    """Questions need a person: stdin and stderr are both a terminal."""
    return sys.stdin.isatty() and sys.stderr.isatty()


def card(
    detection: Mapping[str, Any],
    candidate: Mapping[str, Any],
    strategies: Mapping[str, type[Strategy]],
    language: str = "en",
) -> str:
    """The choice card of one candidate as text for the terminal."""
    title = f", {candidate['title']}" if candidate.get("title") else ""
    lines = [f"Detected: {candidate['resource_type']} ({candidate['scope']}){title}"]
    size = candidate.get("estimate") or {}
    about = [candidate["canonical_url"], *_numbers(size)]
    lines.append("  " + " · ".join(about))
    if detection.get("input") and detection["input"] != candidate["canonical_url"]:
        lines.append(f"  from {detection['input']}")
    lines.append("")
    for number, option in enumerate(candidate["strategies"], 1):
        strategy_id = option["strategy_id"]
        name = _title(strategies.get(strategy_id), language)
        mark = " (recommended)" if option.get("recommended") else ""
        lines.append(f"  {number}. {strategy_id}{': ' + name if name else ''}{mark}")
        lines += [f"     + {text}" for text in option.get("pros") or []]
        lines += [f"     - {text}" for text in option.get("cons") or []]
        lines += [f"     ! {text}" for text in option.get("warnings") or []]
        if option.get("requires"):
            lines.append(f"     needs: {', '.join(option['requires'])}")
        own = option.get("estimate") or {}  # without the numbers of the resource shown above
        estimate = _numbers({k: v for k, v in own.items() if size.get(k) != v})
        if estimate:
            lines.append(f"     estimate: {', '.join(estimate)}")
    return "\n".join(lines)


def asker(
    strategies: Mapping[str, type[Strategy]],
    *,
    language: str = "en",
    skip: str = "q to choose none",
) -> Callable[[dict[str, Any], dict[str, Any]], str | None]:
    """An ``Asker`` for :func:`maruvan_core.drafts.choose` that asks in the terminal."""

    def ask(detection: dict[str, Any], candidate: dict[str, Any]) -> str | None:
        options = [str(option["strategy_id"]) for option in candidate["strategies"]]
        default = next(
            (n for n, o in enumerate(candidate["strategies"], 1) if o.get("recommended")), 1
        )
        click.echo(card(detection, candidate, strategies, language), err=True)
        while True:
            try:
                answer = str(
                    click.prompt(
                        f"Choose a strategy, 1-{len(options)} or {skip}",
                        default=str(default),
                        err=True,
                    )
                ).strip()
            except click.Abort:  # Ctrl-D or Ctrl-C: no choice
                click.echo("", err=True)
                return None
            if answer.lower() in SKIP:
                return None
            if answer in options:
                return answer
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return options[int(answer) - 1]
            click.echo(f"answer a number from 1 to {len(options)}, or {skip}", err=True)

    return ask


def _title(cls: type[Strategy] | None, language: str) -> str:
    if cls is None:
        return ""
    titles = getattr(cls, "title", None) or {}
    return str(titles.get(language) or titles.get("en") or "")


def _numbers(estimate: Mapping[str, Any]) -> list[str]:
    """Known numbers of an estimate for people: sizes in bytes, times in seconds."""
    shown = []
    for key, value in estimate.items():
        if value is None:
            continue
        if key == "bytes" and isinstance(value, int | float):
            shown.append(f"size {human_bytes(value)}")
        elif key in ("seconds", "duration_s") and isinstance(value, int | float):
            shown.append(f"time {human_duration(value)}")
        else:
            shown.append(f"{key} {value}")
    return shown
