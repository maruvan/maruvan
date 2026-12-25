"""``maruvan view``: a finished capture in the browser, from two local servers (FR-EXP-11,
NFR-SEC-02, ADR-0038).

Saved pages are code of other people. They run in an origin of their own, a second server on
another port of 127.0.0.1 that has nothing but this capture:

- :class:`ReplayServer` gives a web capture as a WACZ made on the fly together with
  ReplayWeb.page (the package ``maruvan-replay``), and any other capture as the static view
  of ``maruvan export --format html``, page by page;
- :class:`ShellServer` gives the page around it (:class:`Shell`): what the capture is and
  the list of its pages. It shows the other server in an iframe with ``sandbox`` and never
  runs what is saved. ``maruvan serve`` gives this page from its own server instead.

Both only read. A request must name the server in ``Host`` (DNS rebinding) and carry the
random first part of the path, new in every run: other pages of the browser, and other users
of the computer, cannot guess it. Nothing is kept in cookies, because browsers share them
between the ports of a host.
"""

from __future__ import annotations

import html
import importlib.util
import json
import re
import tempfile
import threading
from functools import cached_property
from importlib.resources import files
from pathlib import Path
from typing import Any, Self
from urllib.parse import parse_qs, quote, urlencode

from ..errors import AccessDenied, UsageError
from ..export import MANIFEST, has_entities, has_web, iter_entities, write_wacz
from ..languages import Language, locale_language
from ..view import LiveView
from ..view_texts import local_time
from ..wacz import VirtualWacz, main_page, saved_address, search_pages
from ..warc import mask_url
from .server import Answer, LocalServer, Request
from .texts import TEXTS

INSTALL_HINT = (
    "uv tool install 'maruvan[view]' (or pip install 'maruvan[view]'; uv sync in a checkout)"
)
PAGE_LIMIT = 50
THUMBNAIL = re.compile(r"data/screenshots/(\d+\.thumb\.webp)")
"""A small picture of a page that ``web.page.browser`` recorded, as its entity names it."""

REPLAY_CSP = (
    "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob: mediastream:; "
    "form-action 'self'; object-src 'none'"
)
"""For everything in the origin of a web copy, the player and its worker included: the
scripts of saved pages run, and nothing in it can reach another host. The server sends it, and
``worker.js`` adds it to what wabac.js answers."""
FILE_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
"""For a saved file opened by itself: an SVG image can hold scripts."""

REPLAY_SANDBOX = "allow-scripts allow-same-origin allow-forms allow-downloads"
STATIC_SANDBOX = "allow-same-origin allow-popups allow-popups-to-escape-sandbox allow-downloads"
"""No scripts. Links to originals open in a new tab."""


PLAYER = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>ReplayWeb.page</title>
<script src="ui.js"></script>
</head>
<body><replay-app-main></replay-app-main></body>
</html>
"""


class ReplayMissing(AccessDenied):
    """ReplayWeb.page is not installed: a person installs it (FR-TOOL-07)."""


def replay_assets() -> Path | None:
    """The folder of ReplayWeb.page, or None without the package ``maruvan-replay``. The
    package is under the AGPL and has no Python code: it is found, not imported."""
    spec = importlib.util.find_spec("maruvan_replay")
    for location in (spec.submodule_search_locations or ()) if spec is not None else ():
        folder = Path(location)
        if all((folder / name).is_file() for name in ("ui.js", "sw.js", "replaywebpage.json")):
            return folder
    return None


class ReplayServer(LocalServer):
    """The origin of the saved content of one capture."""

    def __init__(
        self, capture: Path, workdir: Path, assets: Path | None, language: Language = "en"
    ) -> None:
        self.capture = capture
        self.assets = assets
        self.view: LiveView | None = None
        self.wacz: VirtualWacz | None = None
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        options = manifest.get("strategy", {}).get("options") or {}
        self.dropped_params: list[str] = [str(p) for p in options.get("strip_params") or ()]
        self.wacz_name = f"{manifest['project']['name']}-{capture.name.split('-', 1)[0]}.wacz"
        if assets is not None:
            self.wacz = VirtualWacz(capture / "data" / "web", workdir)
        else:
            self.view = LiveView(capture, workdir, language)
        self.shell_origin = ""
        super().__init__()

    @property
    def sandbox(self) -> str:
        return REPLAY_SANDBOX if self.wacz is not None else STATIC_SANDBOX

    @property
    def start_url(self) -> str:
        """The page for the iframe; for a web copy ``#url=…&ts=…`` after it names the page."""
        if self.wacz is None:
            return f"{self.base_url}index.html"
        query = {
            "source": f"{self.base_url}{quote(self.wacz_name)}",
            "embed": "default",
            "basePageUrl": f"{self.base_url}replay/",
            "config": json.dumps({"injectScripts": ["frames.js"]}),
        }
        return f"{self.base_url}replay/?{urlencode(query)}"

    def server_close(self) -> None:
        super().server_close()
        if self.view is not None:
            self.view.close()

    def answer(self, request: Request) -> Answer | None:
        if self.view is not None:
            return self._static(request, self.view)
        assert self.wacz is not None and self.assets is not None
        script = "text/javascript; charset=utf-8"
        if request.path == "replay/":
            return Answer(PLAYER)
        if request.path == "replay/ui.js":
            return Answer(self.assets / "ui.js", script)
        if request.path == "replay/frames.js":
            # a part of every saved page: links from one frame of a site to another
            return Answer(files(__package__).joinpath("frames.js").read_text("utf-8"), script)
        if request.path == "replay/sw.js" and request.query in ("", "serveIndex=1"):
            text = files(__package__).joinpath("worker.js").read_text(encoding="utf-8")
            return Answer(f"const POLICY = {json.dumps(self.policy)};\n{text}", script)
        if request.path == "replay/wabac.js" and not request.service_worker:
            # only a part of our worker: a saved page must not start it without the policy
            return Answer(self.assets / "sw.js", script)
        if request.path == "replay/saved":
            # worker.js asks about an address that wabac.js did not find, or for which it
            # took the page of another one
            query = parse_qs(request.query)
            url, near = (query.get(name, [""])[0] for name in ("url", "near"))
            web = self.capture / "data" / "web"
            saved = saved_address(web, url, near, dropped=self.dropped_params)
            return Answer(json.dumps({"url": saved}), "application/json")
        if request.path == self.wacz_name:
            return self._wacz(request, self.wacz)
        return None

    def _wacz(self, request: Request, wacz: VirtualWacz) -> Answer:
        if request.has_range or request.head:
            return Answer(wacz.read, "application/wacz", size=wacz.size)
        # the whole file is asked for by "Download Archive" of ReplayWeb.page: a real WACZ
        return Answer(
            lambda out: write_wacz(self.capture, out),
            "application/wacz",
            headers={"Content-Disposition": f'attachment; filename="{self.wacz_name}"'},
        )

    def _static(self, request: Request, view: LiveView) -> Answer | None:
        path = request.path or "index.html"
        page = view.page(path)
        if page is not None:
            return Answer(page)
        found = view.file(path)
        if found is None:
            return None
        source, mime = found
        headers = {"Content-Security-Policy": FILE_CSP}
        if mime.partition("/")[0] not in ("image", "video", "audio"):
            # not opened in place (FR-VIEW-33)
            mime = "application/octet-stream"
            headers["Content-Disposition"] = "attachment"
        return Answer(source, mime, headers=headers)

    @property
    def policy(self) -> str:
        """Only the page of Maruvan shows this server in a frame."""
        if self.wacz is None:
            return f"frame-ancestors {self.shell_origin}"
        return f"{REPLAY_CSP}; frame-ancestors 'self' {self.shell_origin}"


def page_thumbnails(capture: Path) -> dict[str, str]:
    """The names of the thumbnails in ``data/screenshots`` by the address of their page
    (FR-VIEW-12). A capture without screenshots, such as a crawl of a million pages, is not
    read for it."""
    folder = capture / "data" / "screenshots"
    if folder.is_symlink() or not folder.is_dir() or not has_entities(capture):
        return {}
    found: dict[str, str] = {}
    for entity in iter_entities(capture):
        extra = entity.get("extra")
        name = extra.get("thumbnail") if isinstance(extra, dict) else None
        named = THUMBNAIL.fullmatch(str(name))
        if entity.get("kind") == "page" and entity.get("url") and named:
            path = folder / named[1]
            if path.is_file() and not path.is_symlink():  # an imported package may say anything
                found.setdefault(str(entity["url"]), named[1])
    return found


class Shell:
    """The page around the capture. No saved HTML or script is ever part of it."""

    def __init__(self, replay: ReplayServer, language: Language) -> None:
        self.replay = replay
        self.language = language
        self.web = replay.capture / "data" / "web"

    @cached_property
    def thumbnails(self) -> dict[str, str]:
        return page_thumbnails(self.replay.capture)

    def answer(self, request: Request) -> Answer | None:
        if request.path == "":
            query = parse_qs(request.query)
            return Answer(self._page(query.get("page", [""])[0], query.get("item", [""])[0]))
        if request.path in ("shell.js", "shell.css"):
            kind = "javascript" if request.path.endswith(".js") else "css"
            text = files(__package__).joinpath(request.path).read_text(encoding="utf-8")
            return Answer(text, f"text/{kind}; charset=utf-8")
        if request.path == "license.txt" and self.replay.assets is not None:
            return Answer(self.replay.assets / "LICENSE", "text/plain; charset=utf-8")
        if request.path == "pages.json" and self.replay.wacz is not None:
            query = parse_qs(request.query)
            offset = query.get("offset", ["0"])[0]
            found = search_pages(
                self.web,
                query.get("q", [""])[0],
                offset=int(offset) if offset.isascii() and offset.isdigit() else 0,
                limit=PAGE_LIMIT,
            )
            for page in found["pages"]:
                if page["url"] in self.thumbnails:
                    page["thumbnail"] = f"thumbnails/{self.thumbnails[page['url']]}"
            return Answer(json.dumps(found, ensure_ascii=False), "application/json")
        folder, _, name = request.path.partition("/")
        if folder == "thumbnails" and name in self.thumbnails.values():
            return Answer(self.replay.capture / "data" / "screenshots" / name, "image/webp")
        return None

    def policy(self, ancestors: str = "'none'") -> str:
        """``ancestors``: the pages that may show this one in a frame."""
        return (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            f"img-src 'self'; frame-src {self.replay.origin}; form-action 'none'; base-uri 'none'; "
            f"frame-ancestors {ancestors}"
        )

    def _page(self, page: str = "", item: str = "") -> str:
        """``page`` is a saved address and ``item`` an entity to open the capture at; the one
        for a web copy, the other for the static view."""
        texts = TEXTS[self.language]
        capture = self.replay.capture
        manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
        project = manifest["project"]
        title = str(project.get("title") or project["name"])
        url = str(project.get("input_url") or "")
        if self.replay.wacz is not None and not url:
            url = main_page(self.web)[0]
        started = str(manifest["started_at"])
        facts = [f'<time datetime="{_e(started)}">{_e(local_time(started))}</time>']
        if manifest.get("status") != "complete":
            facts.append(f"<strong>{texts['partial']}</strong>")
        if url.lower().startswith(("http://", "https://")):
            facts.append(
                f'<a href="{_e(mask_url(url))}" target="_blank" rel="noreferrer noopener">'
                f"{texts['original']}</a>"
            )
        frame = self.replay.start_url
        if item and self.replay.view is not None:
            place = self.replay.view.place(item)
            frame = f"{self.replay.base_url}{place}" if place else frame
        side = toggle = ""
        credit = texts["static"]
        if self.replay.wacz is not None and self.replay.assets is not None:
            page_url, ts = (page, "") if page else main_page(self.web)
            hash_ = urlencode({"url": page_url, **({"ts": ts} if ts else {})}) if page_url else ""
            frame += f"#{hash_}" if hash_ else ""
            toggle = (
                f'<button id="toggle" type="button" aria-expanded="false" aria-controls="side">'
                f"{texts['pages']}</button>"
            )
            side = (
                f'<nav id="side" aria-label="{texts["pages"]}" hidden>'
                f'<input id="query" type="search" placeholder="{texts["search"]}" '
                f'aria-label="{texts["search"]}">'
                f'<p id="status" role="status" data-none="{texts["none"]}" '
                f'data-error="{texts["error"]}"></p><ul id="pages"></ul>'
                f'<button id="more" type="button" hidden>{texts["more"]}</button></nav>'
            )
            about = json.loads(
                (self.replay.assets / "replaywebpage.json").read_text(encoding="utf-8")
            )
            credit = texts["replay"].format(
                version=_e(about["version"]),
                source=_e(about["source"]),
                worker=_e(about["wabac.js"]["source"]),
            )
        return (
            f'<!DOCTYPE html>\n<html lang="{self.language}">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<title>{_e(title)} — Maruvan</title>\n<link rel="stylesheet" href="shell.css">\n'
            '<script src="shell.js" defer></script>\n</head>\n<body>\n'
            f"<header>{toggle}<h1>{_e(title)}</h1>{' '.join(facts)}</header>\n"
            f"<main>{side}"
            f'<iframe id="content" title="{texts["content"]}" sandbox="{self.replay.sandbox}" '
            f'referrerpolicy="no-referrer" src="{_e(frame)}"></iframe></main>\n'
            f"<footer>{credit}</footer>\n</body>\n</html>\n"
        )


class ShellServer(LocalServer):
    """The origin of the page around the capture, for ``maruvan view``."""

    def __init__(self, shell: Shell) -> None:
        self.shell = shell
        super().__init__()

    def answer(self, request: Request) -> Answer | None:
        return self.shell.answer(request)

    @property
    def policy(self) -> str:
        return self.shell.policy()


def is_website(capture: Path) -> bool:
    """True for a capture that is best seen as a site. A channel or a blog has a web copy
    too, but its messages and posts read better as the static view."""
    if not has_web(capture):
        return False
    manifest = json.loads((capture / MANIFEST).read_text(encoding="utf-8"))
    return not {"message", "post"} & set(manifest.get("stats", {}).get("entities", {}))


class Viewer:
    """A capture in the browser: the server of the saved content and the page around it. Use
    as a context manager, or call :meth:`start` and :meth:`close`.

    ``replay`` asks for the web copy or, when it is False, for the static view; without it
    the capture decides (:func:`is_website`). The page around the capture has a server of its
    own (:attr:`url`), unless ``shell_origin`` names the server that shows :attr:`shell`
    itself, as ``maruvan serve`` does.
    """

    def __init__(
        self,
        capture: Path,
        *,
        replay: bool | None = None,
        language: Language | None = None,
        shell_origin: str | None = None,
    ) -> None:
        if replay and not has_web(capture):
            raise UsageError(f"{capture.name} has no web copy to replay: leave out --replay")
        self.web = is_website(capture) if replay is None else replay
        assets = replay_assets() if self.web else None
        if self.web and assets is None:
            raise ReplayMissing(
                f"{capture.name} is a copy of a website, and showing it needs ReplayWeb.page: "
                f"{INSTALL_HINT}. The text of its pages opens without it: --static"
            )
        self._tmp = tempfile.TemporaryDirectory(prefix="maruvan-view-")
        self._servers: list[LocalServer] = []
        try:
            if language is None:
                language = locale_language()
            self.replay = ReplayServer(capture, Path(self._tmp.name), assets, language)
            self._servers.append(self.replay)
            self.shell = Shell(self.replay, language)
            self._page: ShellServer | None = None
            if shell_origin is None:
                self._page = ShellServer(self.shell)
                self._servers.append(self._page)
                shell_origin = self._page.origin
            self.replay.shell_origin = shell_origin
        except BaseException:
            self.close()
            raise

    @property
    def page(self) -> ShellServer:
        """The server of the page around the capture, when it has one of its own."""
        assert self._page is not None, "another server shows the page of this capture"
        return self._page

    @property
    def url(self) -> str:
        """The address to open. It has the secret of this run."""
        return self.page.base_url

    def __enter__(self) -> Self:
        self.start()
        return self

    def start(self) -> None:
        for server in self._servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            server.running = True

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        for server in self._servers:
            if server.running:
                server.shutdown()
            server.server_close()
        self._servers = []
        self._tmp.cleanup()


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))
