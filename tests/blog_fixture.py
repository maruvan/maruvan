"""A WordPress site that the tests change between two captures, saved with the fake wparc of
``wordpress_fixture.py``.

A name tells a record in the tests: ``posts/3`` is the record 3 of the route ``/wp/v2/posts``.
The history knows only the kind and the ``native_id``.
"""

from __future__ import annotations

import dataclasses
import gzip
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

import wordpress_fixture as wp
from folders_fixture import Source
from maruvan_core.http import HttpSession
from maruvan_strategies.wordpress.absent import ROUTES

Answer = tuple[int, Any, dict[str, str]]
KINDS = {route.path.rsplit("/", 1)[1]: route for route in ROUTES}
"""The routes by the word that begins a name."""


class Blog(Source):
    """``records`` are what the site has, by name with the title; ``hidden`` those that a
    visitor may not read, ``odd`` changes an answer: by the word of the route."""

    strategy = "cms.wordpress.api"

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.records: dict[str, str] = {}
        self.hidden: set[str] = set()
        self.featured: dict[str, int] = {}
        """The image of a post, by the name of the post."""
        self.changes: dict[str, dict[str, Any]] = {}
        """Fields of a record that are not as :meth:`_record` makes them, by its name."""
        self._served: dict[str, tuple[bytes, str]] = {}
        self.uploads = 0
        self.odd: dict[str, Callable[[dict[str, str], Answer], Answer]] = {}
        """Changes the answer to a question of Maruvan, by the word of the route."""
        self.before: Callable[[str, dict[str, str]], None] = lambda word, query: None
        """Called before every list, those of wparc too."""
        self.asked: list[tuple[str, dict[str, str], str | None]] = []
        """The questions of Maruvan: route, query, ``Authorization``."""
        self.options = {"download_media": False, "page_size": 3, "retry_count": 1}

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        tools = self.file.parent / "tools"
        wp.install_wparc(tools)
        monkeypatch.setenv("MARUVAN_TOOLS_DIR", str(tools))
        monkeypatch.setenv("MARUVAN_CREDENTIALS_DIR", str(self.file.parent / "credentials"))
        monkeypatch.delenv("FAKE_WPARC_VERSION", raising=False)
        monkeypatch.setattr(wp.Handler, "answer", self._answer)
        monkeypatch.setattr(wp.Handler, "users_need_login", False)
        monkeypatch.setattr(wp.Handler, "languages", None)
        monkeypatch.setattr(wp.Handler, "requests", [])
        monkeypatch.setattr(wp, "FILES", self._served)
        capture = HttpSession.capture

        async def local(session: HttpSession, url: str, **kwargs: Any) -> Any:
            """A question of Maruvan reaches the fake site, as those of the fake wparc."""
            assert url.startswith((wp.PUBLIC, self.origin))
            parts = urlsplit(url)
            if parts.path.startswith("/wp-json/"):
                self.asked.append(
                    (
                        parts.path.rsplit("/", 1)[1],
                        dict(parse_qsl(parts.query)),
                        kwargs["headers"].get("Authorization"),
                    )
                )
            found = await capture(session, url.replace(wp.PUBLIC, self.origin), **kwargs)
            return dataclasses.replace(found, url=url)

        monkeypatch.setattr(HttpSession, "capture", local)
        with wp.serve() as self.origin:
            monkeypatch.setenv("FAKE_WPARC_HOSTS", json.dumps({wp.HOST: self.origin}))
            self.url = f"{wp.PUBLIC}/"
            yield

    def put(self, *names: str, **titles: str) -> None:
        """What the site has from now on; ``posts_3="…"`` gives a record another title."""
        self.records = {name: self.records.get(name, f"Record {name}") for name in names}
        self.records |= {name.replace("_", "/"): title for name, title in titles.items()}
        for name in self.records:
            self.names[self.of(name)] = name

    def change(self, name: str, **fields: Any) -> None:
        self.changes.setdefault(name, {}).update(fields)

    def upload(self, name: str, content: bytes, **fields: Any) -> None:
        """Another file for a medium, as the library of WordPress puts it there."""
        self._served[_upload(name)] = content, "image/png"
        self.uploads += 1
        date = f"2024-06-01T00:00:{self.uploads:02}"
        details = {"filesize": len(content), "file": f"2024/05/{name.split('/')[1]}.png"}
        self.change(name, modified_gmt=date, media_details=details, **fields)

    def downloads(self) -> list[str]:
        """The media that were asked for since the last call."""
        paths = {_upload(name): name for name in self.records if name.startswith("media/")}
        found = [paths.get(path, path) for path, _ in wp.Handler.requests if "/uploads/" in path]
        wp.Handler.requests.clear()
        return found

    def drop(self, *names: str) -> None:
        for name in names:
            del self.records[name]

    def of(self, name: str) -> tuple[str, str]:
        """The kind and the ``native_id`` of a record."""
        word, number = name.split("/")
        return KINDS[word].kind, KINDS[word].prefix + number

    def there_now(self) -> set[str]:
        return set(self.records)

    @property
    def reasons(self) -> dict[str, str]:
        """What the last capture says of the records that it asked about: name and reason."""
        found = {}
        path = self.capture_dir / "data/normalized/checked.jsonl.gz"
        if path.exists():
            for text in gzip.decompress(path.read_bytes()).decode().splitlines():
                line = json.loads(text)
                found[self.names[line["kind"], line["native_id"]]] = line["reason"]
        return found

    def _answer(self, route: str, query: dict[str, str]) -> Answer | None:
        word = route.rsplit("/", 1)[1]
        if word not in KINDS:
            return None
        self.before(word, query)
        numbers = sorted(
            int(name.split("/")[1]) for name in self.records if name.startswith(f"{word}/")
        )
        if "include" in query:
            asked = {int(one) for one in query["include"].split(",")}
            numbers = [one for one in numbers if one in asked]
        size, page = int(query["per_page"]), int(query.get("page", "1"))
        total, pages = len(numbers), -(-len(numbers) // size)
        if page > max(1, pages):
            return 400, {"code": "rest_post_invalid_page_number"}, {}
        shown = [
            self._record(word, one)
            for one in numbers[(page - 1) * size : page * size]
            if f"{word}/{one}" not in self.hidden
        ]
        if query.get("_fields") == "id":
            shown = [{"id": one["id"]} for one in shown]
        answer = 200, shown, {"X-WP-Total": str(total), "X-WP-TotalPages": str(pages)}
        return self.odd[word](query, answer) if word in self.odd and "page" not in query else answer

    def _record(self, word: str, number: int) -> dict[str, Any]:
        """A record as its route gives it, made of the one in ``wordpress_fixture.py``."""
        name = f"{word}/{number}"
        [record, *_] = wp.LISTS[f"/wp/v2/{word}"]
        title = self.records[name]
        link = f"{wp.PUBLIC}/{name}/"
        changed: dict[str, Any] = {"id": number, "link": link, "slug": f"{word}-{number}"}
        if word in ("users", "categories", "tags"):
            changed["name"] = title
        else:
            changed |= {"title": {"rendered": title}, "author": 1, "parent": 0}
        if word in ("posts", "pages", "comments"):
            changed["content"] = {"rendered": f"<p>{title}</p>", "protected": False}
        if word in ("posts", "pages"):
            changed |= {"excerpt": {"rendered": ""}, "categories": [], "tags": []}
            changed["featured_media"] = self.featured.get(name, 0)
        if word == "comments":
            changed["post"] = 1
        if word == "media":
            changed |= {"source_url": f"{wp.UPLOADS}/{number}.png", "post": 0, "guid": {}}
            changed["media_details"] = {}
        return {**record, **changed, **self.changes.get(name, {})}


def _upload(name: str) -> str:
    """The path of the file of a medium."""
    return f"{wp.UPLOADS.removeprefix(wp.PUBLIC)}/{name.split('/')[1]}.png"
