"""What a site says of the records that a capture does not have and those before had
(FR-VER-04, ADR-0049).

That a record is not in the lists which wparc read does not prove that it was deleted:

- WordPress leaves out of a list, without a word, what the visitor may not read, such as the
  files and the comments of a post that is not public. A page of a list may be empty for that
  reason, and wparc stops at an empty page;
- a list is read by page numbers. When a record is deleted meanwhile, those after it move up,
  and the one that moves over the edge of a page is in none of them.

So the site is asked about each such record: ``?include=ID,ID…``, up to :data:`AT_ONCE` of them
in one request together with a witness, a record that this capture has. An answer without the
witness proves nothing: ``include`` was ignored, or the answer is of something else.

``X-WP-Total`` counts the records that WordPress found before it left out what the visitor may
not read. When it says that there are more than the answer shows, some of those that are not in
it are only closed; the request is then split until it is clear which.
"""

from __future__ import annotations

import asyncio
import base64
import heapq
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from maruvan_core.checked import GONE, PRESENT
from maruvan_core.context import JobContext
from maruvan_core.credentials import AppPassword
from maruvan_core.errors import MaruvanError, StorageUnavailable
from maruvan_core.history import HistoryUnavailable
from maruvan_core.http import Captured

from .wparc import Site, compact_password, request_interval

AT_ONCE = 99
"""Records asked about in one request: with the witness as many as WordPress gives at once."""
WITNESSES = 3
"""How many records are tried as the witness: one may have been deleted a moment ago."""
MAX_ANSWER_BYTES = 20 * 1024 * 1024
"""An old WordPress does not know ``_fields`` and gives whole records."""
REFUSED = (403, 429, 451)
"""After such an answer nothing more is asked (FR-JOB-15)."""
NOT_LISTED = "not_in_the_list"
"""The site shows the record, but the list of wparc did not have it: the capture lacks it."""
NOT_PUBLIC = "not_public"


@dataclass(frozen=True)
class Route:
    kind: str
    file: str
    """The file of wparc with the records."""
    path: str
    prefix: str = ""
    """What the ``native_id`` has before the number of the record."""

    def number(self, native_id: str) -> int | None:
        """The number of a record of this route; ``None`` for one of another route."""
        number = native_id.removeprefix(self.prefix)
        return int(number) if number.isascii() and number.isdigit() else None


ROUTES = (
    Route("post", "wp_v2_posts.jsonl", "/wp/v2/posts"),
    Route("page", "wp_v2_pages.jsonl", "/wp/v2/pages"),
    Route("media", "wp_v2_media.jsonl", "/wp/v2/media"),
    Route("comment", "wp_v2_comments.jsonl", "/wp/v2/comments"),
    Route("account", "wp_v2_users.jsonl", "/wp/v2/users"),
    Route("taxonomy", "wp_v2_categories.jsonl", "/wp/v2/categories", "category:"),
    Route("taxonomy", "wp_v2_tags.jsonl", "/wp/v2/tags", "post_tag:"),
)


@dataclass
class Answers:
    """What is known of the records that the capture does not have."""

    lines: list[dict[str, str]] = field(default_factory=list)
    """Lines of ``checked`` (:mod:`maruvan_core.checked`)."""
    whole: bool = True
    """Every record that was known has a line or is in the capture."""

    def say(self, route: Route, numbers: list[int], state: str, reason: str) -> None:
        self.lines += [
            {"kind": route.kind, "native_id": f"{route.prefix}{one}", "state": state}
            | {"reason": reason}
            for one in numbers
        ]


class NoAnswer(Exception):
    """The site did not say anything that proves something."""


@dataclass(frozen=True)
class _Shown:
    ids: frozenset[int]
    total: int
    """How many there are, also of those that the visitor may not read."""


class AbsentRecords:
    """The records that captures before had and this one does not have."""

    def __init__(
        self, ctx: JobContext, site: Site, data_dir: Path, login: AppPassword | None
    ) -> None:
        self.ctx = ctx
        self.site = site
        self.data_dir = data_dir
        self.login = login
        self.answers = Answers()
        self.total = 0

    async def ask(self) -> Answers:
        self.ctx.events.emit(
            "log", level="debug", message="looking for records that only the captures before have"
        )
        try:
            absent = await asyncio.to_thread(self._absent)
        except HistoryUnavailable as exc:  # the capture does without it
            self._unknown(f"the captures before could not be read: {exc}")
            return self.answers
        self.total = sum(len(numbers) for numbers, _ in absent.values())
        if not self.total:
            return self.answers
        self.ctx.start_warc("api", prefix="wordpress")
        self.ctx.events.emit(
            "log",
            level="info",
            message=(
                f"asking {self.site.origin} about {self.total} records that the captures before "
                "had and this one does not have"
            ),
        )
        for route, (numbers, witnesses) in absent.items():
            try:
                await self._ask_about(route, numbers, witnesses)
            except NoAnswer as exc:
                self._unknown(f"{route.path}: {exc}")
            except StorageUnavailable:
                raise
            except MaruvanError as exc:  # the connection, or a site that refuses requests
                self._unknown(f"{route.path}: {exc}")
                break
        return self.answers

    def _unknown(self, reason: str) -> None:
        self.answers.whole = False
        self.ctx.events.warning(
            f"it is not known whether the missing records are deleted: {reason}"
        )

    # --- which ------------------------------------------------------------------------------

    def _absent(self) -> dict[Route, tuple[list[int], list[int]]]:
        """The numbers of the absent records of each route, and those of the witnesses. A route
        that wparc could not read has no file: the site is not asked about its records."""
        saved: dict[Route, set[int] | None] = {}
        absent: dict[Route, list[int]] = {}
        for kind, native_id in self.ctx.previous.known():
            for route in ROUTES:
                number = route.number(native_id) if route.kind == kind else None
                if number is None:
                    continue
                if route not in saved:  # the files are read only when there is something to find
                    saved[route] = _numbers(self.data_dir / route.file)
                there = saved[route]
                if there is None:
                    self.answers.whole = False
                elif number not in there:
                    absent.setdefault(route, []).append(number)
        return {
            route: (sorted(numbers), heapq.nsmallest(WITNESSES, saved[route] or ()))
            for route in ROUTES
            if (numbers := absent.get(route))
        }

    # --- the questions ----------------------------------------------------------------------

    async def _ask_about(self, route: Route, numbers: list[int], witnesses: list[int]) -> None:
        url = self._url(route)
        if not witnesses:
            if (await self._shown(f"{url}?per_page=1&_fields=id")).total:
                raise NoAnswer("the site has records of this kind, but does not show them")
            self.answers.say(route, numbers, GONE, "none_left")
            return
        batches = [numbers[at : at + AT_ONCE] for at in range(0, len(numbers), AT_ONCE)][::-1]
        while batches:
            batch = batches.pop()
            asked = ",".join(str(one) for one in (*batch, witnesses[0]))
            shown = await self._shown(
                f"{url}?include={asked}&per_page=100&orderby=id&order=asc&_fields=id"
            )
            if not shown.ids <= {*batch, witnesses[0]}:
                raise NoAnswer("the answer has records that were not asked about")
            if witnesses[0] not in shown.ids:
                witnesses = witnesses[1:]
                if not witnesses:
                    raise NoAnswer("the answer lacks a record that the site has just shown")
                batches.append(batch)
                continue
            self._judge(route, batch, shown, batches)

    def _judge(
        self, route: Route, batch: list[int], shown: _Shown, batches: list[list[int]]
    ) -> None:
        rest = [one for one in batch if one not in shown.ids]
        closed = shown.total - len(shown.ids)
        if closed > len(rest):
            raise NoAnswer("the answer counts more records than were asked about")
        self.answers.say(route, [one for one in batch if one in shown.ids], PRESENT, NOT_LISTED)
        if not closed:
            self.answers.say(route, rest, GONE, "not_in_the_answer")
        elif closed == len(rest):
            self.answers.say(route, rest, PRESENT, NOT_PUBLIC)
        else:
            half = len(rest) // 2
            batches += [rest[half:], rest[:half]]
        self.ctx.events.progress("check", done=len(self.answers.lines), total=self.total)

    async def _shown(self, url: str) -> _Shown:
        """The records of an answer; :class:`NoAnswer` when it is not a whole list."""
        await self.ctx.pace(url, request_interval(self.ctx.network))
        headers = {"Accept": "application/json", **self._auth(url)}
        captured = await self.ctx.http.capture(url, max_bytes=MAX_ANSWER_BYTES, headers=headers)
        try:
            self._record(captured)
            body = captured.body_path.read_bytes()
        finally:
            captured.body_path.unlink(missing_ok=True)
        if captured.status in REFUSED:
            raise self.ctx.http.refusal(url.partition("?")[0], captured.status)
        if captured.status != 200 or captured.truncated:
            raise NoAnswer(f"HTTP {captured.status}")
        try:
            rows = json.loads(body)
        except ValueError:
            rows = None
        if not isinstance(rows, list):
            raise NoAnswer("the answer is not a list")
        ids = [row.get("id") if isinstance(row, dict) else None for row in rows]
        total, pages = (_header(captured, f"x-wp-{name}") for name in ("total", "totalpages"))
        shown = frozenset(one for one in ids if type(one) is int)
        if total is None or pages is None or pages > 1 or not len(shown) == len(ids) <= total:
            raise NoAnswer("the answer is not a whole list of records")
        return _Shown(shown, total)

    def _record(self, captured: Captured) -> None:
        recorder = self.ctx.recorder
        assert recorder is not None  # started before the first question
        with captured.body_path.open("rb") as payload:
            recorder.write_exchange(
                method=captured.method,
                url=captured.url,
                request_headers=captured.request_headers,
                status=captured.status,
                reason=captured.reason,
                http_version=captured.http_version,
                response_headers=captured.response_headers,
                payload=payload,
                payload_length=captured.size,
                truncated=captured.truncated,
                ip_address=captured.ip,
            )

    # --- where ------------------------------------------------------------------------------

    def _url(self, route: Route) -> str:
        """The address that wparc read: the link of the route in the index of the API, which
        may be the one with ``www.``, but never another site."""
        try:
            index = json.loads((self.data_dir / "wp-json.json").read_text(encoding="utf-8"))
            link = index["routes"][route.path]["_links"]["self"]
            link = link[0] if isinstance(link, list) else link
            parts = urlsplit(str(link["href"] if isinstance(link, dict) else link))
        except (OSError, ValueError, LookupError, TypeError):
            parts = urlsplit("")
        host = parts.netloc.lower()
        if host.removeprefix("www.") != self.site.host.removeprefix("www.") or parts.query:
            return self.site.api_root + route.path.lstrip("/")
        return f"{self.site.scheme}://{host}{parts.path}"

    def _auth(self, url: str) -> dict[str, str]:
        """The login that wparc has, for the host it is bound to and only over HTTPS."""
        parts = urlsplit(url)
        if self.login is None or parts.scheme != "https" or parts.netloc != self.site.host:
            return {}
        pair = f"{self.login.login}:{compact_password(self.login)}"
        return {"Authorization": f"Basic {base64.b64encode(pair.encode()).decode()}"}


def _numbers(path: Path) -> set[int] | None:
    """The ids of the records in a file of wparc; ``None`` when there is no such file."""
    if not path.is_file():
        return None
    return set(_ids(path))


def _ids(path: Path) -> Iterator[int]:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and type(item.get("id")) is int:
                yield item["id"]


def _header(captured: Captured, name: str) -> int | None:
    for one, value in captured.response_headers:
        if one.lower() == name and value.isascii() and value.isdigit():
            return int(value)
    return None


__all__ = ["AT_ONCE", "NOT_LISTED", "NOT_PUBLIC", "ROUTES", "AbsentRecords", "Answers", "Route"]
