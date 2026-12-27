"""Wikis that the tests change between two captures, one for each ``wiki.*`` strategy: the same
pages and files on the fake servers of ``wiki_servers.py``.

A name tells an item in the tests: ``main/home`` is the page ``home`` of the space ``main``, and
``main/home/a.png`` a file that belongs to it. The history knows only the ``native_id`` of each
engine.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import pytest

from folders_fixture import Source
from wiki_servers import (
    FakeConfluence,
    FakeDokuWiki,
    FakeMediaWiki,
    FakeWikiJs,
    FakeXWiki,
    Reply,
    html_reply,
    serve_app,
)

PAGES, FILES, SPACES = "pages", "files", "spaces"
"""What a request for a list asks for."""


class Wiki(Source):
    """``denied`` are pages and files that answer HTTP 500, ``odd`` changes an answer: by the
    name of a page or file, ``pages`` for the lists of pages, ``files`` for those of files."""

    lists = True
    """Whether its lists tell what is gone; else the wiki is asked about every known page."""
    attached = False
    """Whether files belong to pages for the engine too."""
    space_option = ""
    """The option that chooses spaces."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self.pages: dict[str, str] = {}
        self.files: dict[str, bytes] = {}
        self.odd: dict[str, Callable[[Reply], Reply]] = {}
        self.numbers: dict[str, int] = {}
        self.noise = 0
        self.trail: dict[str, list[tuple[int, Any]]] = {}
        """The versions of every page and file since it was made: the number of the :meth:`put`
        that made each one, which tells its time, and the content."""

    def app(self) -> Any:
        """The server, made anew."""
        raise NotImplementedError

    def address(self, base: str) -> str:
        raise NotImplementedError

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        """What a request is about: a name, ``pages`` or ``files``."""
        raise NotImplementedError

    @contextmanager
    def serve(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        self.fake = self.app()
        self.fake.lag_once = False  # of MediaWiki, which waits for it

        def answer(method: str, path: str, query: dict[str, str], body: bytes) -> Reply:
            name = self.asked(path, query, body)
            if name in self.denied:
                return html_reply("<h1>Internal Server Error</h1>", 500)
            reply: Reply = self.fake(method, path, query, body)
            return self.odd[name](reply) if name in self.odd else reply

        with serve_app(answer) as (base, self.log):
            self.fake.base = base
            self.url = self.address(base)
            yield

    def put(self, pages: dict[str, str], files: dict[str, bytes] | None = None) -> None:
        """What the wiki has from now on."""
        self.pages, self.files = dict(pages), dict(files or {})
        for name in self.pages:
            self.names["page", self.page_id(name)] = name
        for name in self.files:
            self.names["file", self.file_id(name)] = name
        self.noise += 1  # what changes with every request and no reader sees
        now = {**self.pages, **self.files}
        self.trail = {name: self.trail.get(name, []) for name in now}
        for name, content in now.items():
            if not self.trail[name] or self.trail[name][-1][1] != content:
                self.trail[name].append((self.noise, content))
        self.show()

    def older(self, name: str) -> list[tuple[int, Any]]:
        """The versions of a page before the current one, the oldest first."""
        return self.trail[name][:-1]

    def since(self, name: str) -> int:
        """When the current version was made."""
        return self.trail[name][-1][0]

    def number(self, name: str) -> int:
        return self.numbers.setdefault(name, len(self.numbers) + 1)

    def page_id(self, name: str) -> str:
        return str(self.number(name))

    def file_id(self, name: str) -> str:
        raise NotImplementedError

    def there_now(self) -> set[str]:
        return {*self.pages, *self.files}

    def named(self, native_id: str) -> str:
        return next((name for (_, one), name in self.names.items() if one == native_id), native_id)

    def without_list(self, reply: Reply) -> Reply:
        """The same answer without the list that it was asked for."""
        raise NotImplementedError

    def with_an_odd_item(self, reply: Reply) -> Reply:
        """The same answer with an item that has no name."""
        raise NotImplementedError

    @property
    def listed(self) -> dict[str, set[str]]:
        """The kinds that the last capture listed as a whole, each with what it left out."""
        found = {}
        for area in self.areas:
            [kind] = area["kinds"]
            assert "of" not in area and area["only"]["api"]
            if area["by"] == "listing":
                found[kind] = {self.named(one) for one in area.get("except", ())}
        return found

    @property
    def whole(self) -> dict[str, set[str]]:
        """What ``listed`` is when everything could be read."""
        return {"page": set(), "file": set()} if self.lists else {}


def json_of(reply: Reply, change: Callable[[Any], Any]) -> Reply:
    """An answer with other JSON; an error stays as it is."""
    status, headers, body = reply
    if status != 200:
        return reply
    return status, headers, json.dumps(change(json.loads(body))).encode()


class MediaWiki(Wiki):
    strategy = "wiki.mediawiki.api"
    space_option = "namespaces"
    legacy = False
    spaces = ("main", "talk")

    def app(self) -> FakeMediaWiki:
        return FakeMediaWiki(legacy=self.legacy)

    def address(self, base: str) -> str:
        return f"{base}/wiki/Main_Page"

    def file_id(self, name: str) -> str:
        return name.replace("/", "-")

    def show(self) -> None:
        self.fake.pages = [
            {
                "pageid": self.number(name),
                "ns": self.spaces.index(name.split("/")[0]),
                "title": name,
                "touched": f"2024-01-01T00:00:{self.noise:02}Z",
                "revisions": [
                    {
                        "revid": self.number(f"{name} {turn}"),
                        "parentid": 0,
                        "user": "Admin",
                        "timestamp": f"2020-01-01T00:{turn:02}:00Z",
                        "size": len(text),
                        "sha1": hashlib.sha1(text.encode()).hexdigest(),
                        "content": text,
                    }
                    for turn, text in self.trail[name]
                ],
            }
            for name in self.pages
        ]
        self.fake.files = {self.file_id(name): content for name, content in self.files.items()}
        self.fake.uploaded = {
            self.file_id(name): f"2020-01-02T00:{self.since(name):02}:00Z" for name in self.files
        }

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        if path.startswith("/images/"):
            return self.named(path.removeprefix("/images/"))
        lists = {"allpages": PAGES, "allimages": FILES}
        return lists.get(query.get("list", "")) or self.named(query.get("pageids", ""))

    def choice(self, *spaces: str) -> dict[str, Any]:
        return {"namespaces": [self.spaces.index(one) for one in spaces]}

    def without_list(self, reply: Reply) -> Reply:
        return json_of(reply, lambda data: {"batchcomplete": True})

    def with_an_odd_item(self, reply: Reply) -> Reply:
        def change(data: Any) -> Any:
            for items in data["query"].values():
                items.append({"ns": 0, "size": 1})
            return data

        return json_of(reply, change)


class OldMediaWiki(MediaWiki):
    legacy = True


class DokuWiki(Wiki):
    strategy = "wiki.dokuwiki.api"
    space_option = "namespaces"

    def app(self) -> FakeDokuWiki:
        return FakeDokuWiki()

    def address(self, base: str) -> str:
        return f"{base}/dokuwiki/doku.php"

    def page_id(self, name: str) -> str:
        return name.replace("/", ":")

    file_id = page_id

    def show(self) -> None:
        start = 1_600_000_000
        self.fake.old = {
            self.page_id(name): [
                (start + turn * 60, text, "edit", "ann", False)
                for turn, text in reversed(self.older(name))
            ]
            for name in self.pages
        }
        self.fake.edited = {
            self.page_id(name): start + self.since(name) * 60 for name in self.pages
        }
        self.fake.saved = {self.file_id(name): start + self.since(name) * 60 for name in self.files}
        self.fake.sources = {self.page_id(name): text for name, text in self.pages.items()}
        self.fake.media = {self.file_id(name): content for name, content in self.files.items()}

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        if path.endswith("/ajax.php"):
            return FILES
        if path.endswith("/fetch.php"):
            return self.named(query["media"])
        action = query.get("do", "")
        if action in ("export_raw", "revisions"):
            return self.named(query["id"])
        return PAGES if action == "index" else None

    def choice(self, *spaces: str) -> dict[str, Any]:
        return {"namespaces": list(spaces)}

    def without_list(self, reply: Reply) -> Reply:
        """The page of a wiki that shows its tree in its own way, or knows no media manager."""
        status, headers, body = reply
        text = body.decode().replace('id="index__tree"', 'id="my-tree"').replace('id="h_:', 'x="')
        return status, headers, text.replace('class="nothing"', "").encode()

    def with_an_odd_item(self, reply: Reply) -> Reply:
        status, headers, body = reply
        odd = '<li class="level1"><a href="/dokuwiki/doku.php" class="idx_dir">?</a></li>'
        text = body.decode().replace('<ul class="idx">', f'<ul class="idx">{odd}')
        text = text.replace("</h1>", '</h1><a href="/dokuwiki/lib/exe/detail.php?media=x.png">')
        return status, headers, text.encode()


class Confluence(Wiki):
    strategy = "wiki.confluence.api"
    space_option = "spaces"
    attached = True
    root = "/confluence"
    spaces = ("main", "talk")

    def app(self) -> FakeConfluence:
        return FakeConfluence()

    def address(self, base: str) -> str:
        return f"{base}{self.root}/"

    def file_id(self, name: str) -> str:
        return f"att{self.number(name)}"

    def show(self) -> None:
        self.fake.spaces = {one: one.title() for one in self.spaces}
        self.fake.pages = {
            self.page_id(name): {
                "title": name,
                "type": "blogpost" if "/blog" in name else "page",
                "space": name.split("/")[0],
                "versions": [text for _, text in self.trail[name]],
                "created": f"2022-01-{self.trail[name][0][0]:02}T00:00:00.000Z",
            }
            for name in self.pages
        }
        self.fake.uploads = {self.file_id(name): self.since(name) for name in self.files}
        self.fake.attachments = {}
        for name, content in self.files.items():
            page, _, title = name.rpartition("/")
            files = self.fake.attachments.setdefault(self.page_id(page), {})
            files[self.file_id(name)] = (title, content)

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        parts = path.removeprefix(self.root).strip("/").split("/")
        if parts[0] == "download":
            page = self.named(parts[2])
            return f"{page}/{parts[3]}"
        if "spaceKey" in query:
            return PAGES
        if parts[-1] == "attachment":
            return FILES
        if parts == ["rest", "api", "space"]:
            return SPACES
        return self.named(parts[3]) if parts[:3] == ["rest", "api", "content"] else None

    def choice(self, *spaces: str) -> dict[str, Any]:
        return {"spaces": list(spaces)}

    def without_list(self, reply: Reply) -> Reply:
        return json_of(reply, lambda data: {"message": "try again"})

    def with_an_odd_item(self, reply: Reply) -> Reply:
        return json_of(reply, lambda data: {**data, "results": [*data["results"], "?"]})


class ConfluenceCloud(Confluence):
    root = "/wiki"

    def address(self, base: str) -> str:
        self.options = {"api_version": "v2", "base_url": f"{base}/wiki"}
        return super().address(base)

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        parts = path.removeprefix(f"{self.root}/api/v2").strip("/").split("/")
        if parts[0] == "spaces" and len(parts) == 3:
            return PAGES
        if parts[-1] == "attachments":
            return FILES
        if parts == ["spaces"]:
            return SPACES
        if parts[0] in ("pages", "blogposts"):
            return self.named(parts[1])
        return super().asked(path, query, body)


class XWiki(Wiki):
    strategy = "wiki.xwiki.api"
    lists = False
    attached = True
    space_option = "spaces"
    version = "16.10.5"
    together = True
    """Whether the attachments come with their page."""

    def app(self) -> FakeXWiki:
        fake = FakeXWiki()
        fake.version = self.version
        return fake

    def address(self, base: str) -> str:
        return f"{base}/xwiki/bin/view/Main/"

    @staticmethod
    def space(name: str) -> str:
        """A space of a space, as XWiki writes it: a dot in a name is no separator."""
        return ".".join(re.sub(r"([.:\\])", r"\\\1", one) for one in name.split("/"))

    def page_id(self, name: str) -> str:
        return f"xwiki:{self.space(name)}.WebHome"

    def file_id(self, name: str) -> str:
        page, _, title = name.rpartition("/")
        return f"{self.page_id(page)}@{self.fake.file_reference(title)}"

    def show(self) -> None:
        self.fake.pages = {
            self.page_id(name): {
                "space": self.space(name),
                "name": "WebHome",
                "path": "/".join(f"spaces/{quote(one, safe='')}" for one in name.split("/"))
                + "/pages/WebHome",
                "versions": [(f"{turn}.1", text) for turn, text in self.trail[name]],
            }
            for name in sorted(self.pages)
        }
        self.fake.uploads = {self.file_id(name): self.since(name) for name in self.files}
        self.fake.attachments = {}
        for name, content in self.files.items():
            page, _, title = name.rpartition("/")
            self.fake.attachments.setdefault(self.page_id(page), {})[title] = content

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        if path.startswith("/xwiki/bin/download/"):
            return unquote(path).removeprefix("/xwiki/bin/download/").replace("/WebHome", "")
        route = path.removeprefix("/xwiki/rest/wikis/xwiki/")
        if route == "pages":
            return PAGES
        if route.endswith("/attachments"):
            return FILES
        if route.endswith("/pages/WebHome"):
            if self.together and FILES in self.odd and "attachments" in query:
                return FILES
            parts = route.removesuffix("/pages/WebHome").split("/")
            return "/".join(unquote(one) for one in parts[1::2])
        return None

    def choice(self, *spaces: str) -> dict[str, Any]:
        return {"spaces": list(spaces)}

    def without_list(self, reply: Reply) -> Reply:
        return json_of(reply, lambda data: {**data, "attachments": {}} if self.about(data) else {})

    def with_an_odd_item(self, reply: Reply) -> Reply:
        def change(data: Any) -> Any:
            if self.about(data):
                return {**data, "attachments": change(data["attachments"])}
            return {name: [*items, {}] for name, items in data.items()}

        return json_of(reply, change)

    @staticmethod
    def about(data: Any) -> bool:
        """Whether an answer is a page, not a list."""
        return "content" in data


class OldXWiki(XWiki):
    """The list of the attachments is an answer of its own."""

    version = "7.2"
    together = False


class WikiJs(Wiki):
    strategy = "wiki.wikijs.graphql"

    def app(self) -> FakeWikiJs:
        return FakeWikiJs(source=True, history=True)

    def address(self, base: str) -> str:
        return f"{base}/en/home"

    def file_id(self, name: str) -> str:
        return f"asset:{self.number(name)}"

    def show(self) -> None:
        self.fake.pages = {
            self.number(name): {
                "path": name,
                "title": name,
                "body": text,
                "updated": f"2024-03-01T00:{self.since(name):02}:00.000Z",
            }
            for name, text in self.pages.items()
        }
        self.fake.versions = {
            self.number(name): [(10 + turn, "edit", text) for turn, text in self.older(name)]
            for name in self.pages
        }
        self.fake.updated = {
            self.number(name): f"2024-03-01T00:{self.since(name):02}:00.000Z" for name in self.files
        }
        self.fake.folders, self.fake.assets = {}, {}
        for name, content in self.files.items():
            above, path = 0, ""
            *slugs, title = name.split("/")
            for slug in slugs:
                path += f"/{slug}"
                folder = self.number(path)
                self.fake.folders[folder] = (above, slug)
                above = folder
            self.fake.assets[self.number(name)] = (above, title, content)

    def asked(self, path: str, query: dict[str, str], body: bytes) -> str | None:
        if path != "/graphql":
            return path.removeprefix("/s").removeprefix("/en").removeprefix("/")
        asked = json.loads(body)["query"]
        if "list(orderBy" in asked:
            return PAGES
        return FILES if "assets" in asked else None

    def without_list(self, reply: Reply) -> Reply:
        return json_of(reply, lambda data: {"data": {"pages": None, "assets": None}})

    def with_an_odd_item(self, reply: Reply) -> Reply:
        def change(data: Any) -> Any:
            for lists in data["data"].values():
                for items in lists.values():
                    items.append({"title": "?"})
            return data

        return json_of(reply, change)


WIKIS = (MediaWiki, OldMediaWiki, DokuWiki, Confluence, ConfluenceCloud, XWiki, OldXWiki, WikiJs)
