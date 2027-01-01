"""Measure how well and how fast links are recognized (AC-02, NFR-PERF-03).

It recognizes the links of `tests/fixtures/reference-links.yaml`, which are real public
addresses, each as `maruvan detect LINK` does it, and compares what was found with what the
file says. So it needs the network and is no test: run it before a release, and after a change
of a detector with the types that it touches.

    uv run python scripts/measure_detection.py                        # all: two minutes
    uv run python scripts/measure_detection.py --type website.wordpress --type web.page
    uv run python scripts/measure_detection.py --proxy socks5://127.0.0.1:1080

Links of one host go one after another, so no site gets more requests than from a person who
pastes them. A link that does not answer from this network, or that only shows a bot check, says
nothing about the recognition: it is listed, and not counted. The script exits with 1 when less
than 95% of the others have the right type, when 90% of them take longer than 10 seconds, or when
fewer than 200 of them are left.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from maruvan_core.detect import detect, normalize_url

LINKS = Path(__file__).resolve().parents[1] / "tests/fixtures/reference-links.yaml"
RIGHT = 0.95
LIMIT_S = 10.0
AT_LEAST = 200
AT_ONCE = 12
PAUSE_S = 1.0
"""Between two links of one host."""
ANSWERS = frozenset({"available", "redirected"})


@dataclass(frozen=True)
class Link:
    """A link and what it is."""

    url: str
    type: str
    """The type of the first candidate."""
    scope: str | None = None
    site: str | None = None
    """The type of the site that the page belongs to, which is offered too."""


@dataclass
class Result:
    link: Link
    seconds: float = 0.0
    availability: str = ""
    found: list[str] = field(default_factory=list)
    """Types and scopes of the candidates, as ``web.page/page``."""
    problem: str | None = None
    """Why the link is not counted."""
    error: str | None = None
    """What Maruvan failed with, which counts as a wrong type."""

    @property
    def right(self) -> bool:
        return not self.problem and is_right(self.link, self.found)


def read_links(path: Path) -> list[Link]:
    """The links of the file, each with what its group says."""
    groups = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [
        Link(url, group["type"], group.get("scope"), group.get("site"))
        for group in groups
        for url in group["links"]
    ]


def is_right(link: Link, found: Sequence[str]) -> bool:
    """Whether the first candidate is what the link is, and the site of a page is among them."""
    if not found:
        return False
    kind, scope = found[0].split("/")
    return (
        kind == link.type
        and (link.scope is None or scope == link.scope)
        and (link.site is None or f"{link.site}/site" in found)
    )


def result_of(link: Link, document: Mapping[str, Any], seconds: float) -> Result:
    """What a document of `maruvan detect` says about the link."""
    availability = document["availability"]
    return Result(
        link,
        seconds,
        availability,
        [f"{c['resource_type']}/{c['scope']}" for c in document["candidates"]],
        None if availability in ANSWERS else availability,
    )


async def measure(links: Sequence[Link], network: Mapping[str, Any] | None) -> list[Result]:
    """Recognize each link, those of one host one after another."""
    hosts: dict[str, asyncio.Lock] = {}
    limit = asyncio.Semaphore(AT_ONCE)

    async def one(link: Link) -> Result:
        host = urlsplit(normalize_url(link.url)).netloc
        async with hosts.setdefault(host, asyncio.Lock()):
            async with limit:
                started = time.perf_counter()
                try:
                    document = await detect(link.url, network=network)
                except Exception as exc:  # a mistake in Maruvan: a site never causes one
                    result = Result(link, time.perf_counter() - started, error=repr(exc))
                else:
                    result = result_of(link, document, time.perf_counter() - started)
            print(".", end="", file=sys.stderr, flush=True)
            await asyncio.sleep(PAUSE_S)
        return result

    return list(await asyncio.gather(*(one(link) for link in links)))


def p90(seconds: Sequence[float]) -> float:
    ordered = sorted(seconds)
    return ordered[max(0, -(-len(ordered) * 9 // 10) - 1)] if ordered else 0.0


def report(results: Sequence[Result]) -> Iterator[str]:
    """The table by type, and the links that need a look."""
    counted = [r for r in results if r.problem is None]
    yield f"{'type':<26}{'links':>6}{'answer':>8}{'right':>7}{'median':>9}{'p90':>8}"
    kinds = Counter(r.link.type for r in results)
    for kind, links in [*sorted(kinds.items()), ("all", len(results))]:
        mine = [r for r in counted if kind in (r.link.type, "all")]
        seconds = [r.seconds for r in mine]
        middle = statistics.median(seconds) if seconds else 0.0
        yield (
            f"{kind:<26}{links:>6}{len(mine):>8}{sum(r.right for r in mine):>7}"
            f"{middle:>7.1f} s{p90(seconds):>6.1f} s"
        )
    for r in counted:
        if not r.right:
            site = f" of {r.link.site}" if r.link.site else ""
            scope = f"/{r.link.scope}" if r.link.scope else ""
            found = r.error or ", ".join(r.found) or "nothing"
            yield f"WRONG   {r.link.url}: {r.link.type}{scope}{site}, found {found}"
    for r in counted:
        if r.seconds > LIMIT_S:
            yield f"SLOW    {r.link.url}: {r.seconds:.1f} s"
    for r in results:
        if r.problem is not None:
            yield f"NO ANSWER  {r.link.url}: {r.problem}"


def passes(results: Sequence[Result], at_least: int = AT_LEAST) -> bool:
    counted = [r for r in results if r.problem is None]
    return (
        len(counted) >= at_least
        and sum(r.right for r in counted) >= RIGHT * len(counted)
        and p90([r.seconds for r in counted]) <= LIMIT_S
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--links", type=Path, default=LINKS, help="another file of links")
    parser.add_argument("--type", action="append", help="only links of this type, repeatable")
    parser.add_argument("--proxy", help="recognize through this proxy")
    parser.add_argument("--json", type=Path, help="write what was found for each link")
    args = parser.parse_args()
    links = [k for k in read_links(args.links) if not args.type or k.type in args.type]
    results = asyncio.run(measure(links, {"proxy": args.proxy} if args.proxy else None))
    print(file=sys.stderr)
    print("\n".join(report(results)))
    if args.json:
        rows = [
            {
                "url": r.link.url,
                "type": r.link.type,
                "right": r.right,
                "availability": r.availability,
                "found": r.found,
                "seconds": round(r.seconds, 2),
            }
            for r in results
        ]
        args.json.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    enough = 1 if args.type or args.links != LINKS else AT_LEAST
    if not passes(results, enough):
        print(
            f"FAILED: at least {enough} links, {RIGHT:.0%} right, p90 {LIMIT_S:.0f} s",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
