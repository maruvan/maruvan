"""The HTTP side of ``maruvan serve``: who may ask, and what is sent (NFR-SEC-01, NFR-SEC-02).

- The server listens on 127.0.0.1 only. ``Host`` must name it, which stops DNS rebinding, and
  an ``Origin`` of any other page, the saved content included, is refused.
- Every request to the API carries the token of this run in ``Authorization``, never in a
  cookie: a browser sends cookies of 127.0.0.1 to every port, the one of saved pages too.
- The files of the pages hold no data and need no token. The page gets it from the part of
  the address after ``#``, which a browser does not send, or for a one-time code.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import secrets
import sys
import threading
import time
from importlib.resources import files
from io import BufferedIOBase
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, unquote

from pydantic import BaseModel

from maruvan_core.viewer.server import SECRET_BYTES, Answer, LocalHandler, LocalServer, Request

from . import routes
from .api import Api
from .events import Hub
from .failures import ApiError, error_document, failure_of
from .opened import FilesServer
from .views import PREFIX as VIEW_PREFIX
from .views import Views

log = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024
"""Bytes of a request, but not of a file that is sent (``Route.file``)."""
FILE_CHUNK = 1024 * 1024
CODE_LIFE = 120.0
"""Seconds a one-time code of the address for the browser works."""

POLICY = (
    "default-src 'self'; img-src 'self' data: {files}; media-src {files}; object-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-src 'self' {files}; frame-ancestors 'none'"
)
"""For the pages of the interface. A frame in them is the page around a capture, of this server
too, whose own policy names the one origin with its saved content, or a saved PDF. That, and
the pictures and films of a viewer, come from the server that has only files
(:mod:`.opened`)."""

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
"""Not from the system: on Windows its registry may call a script plain text."""

NO_PAGES = """<!DOCTYPE html>
<html lang="{language}">
<head><meta charset="utf-8"><title>Maruvan</title></head>
<body><h1>Maruvan</h1><p>{text}</p></body>
</html>
"""
NO_PAGES_TEXT = {
    "en": "The server works, but this version has no pages of the interface yet. Until then "
    "use the maruvan command.",
    "ru": "Сервер работает, но страниц интерфейса в этой версии ещё нет. Пока пользуйтесь "
    "командой maruvan.",
    "hy": "Սերվերն աշխատում է, բայց այս տարբերակում միջերեսի էջերը դեռ չկան։ Առայժմ օգտագործեք "
    "maruvan հրամանը։",
    "fr": "Le serveur fonctionne, mais cette version n’a pas encore les pages de l’interface. "
    "D’ici là, utilisez la commande maruvan.",
    "de": "Der Server läuft, aber diese Version hat noch keine Seiten der Oberfläche. "
    "Benutzen Sie bis dahin den Befehl maruvan.",
}


def built_pages() -> Path:
    """The folder of the built pages in the package."""
    return Path(str(files(__package__).joinpath("ui")))


class InterfaceServer(LocalServer):
    allow_reuse_address = os.name != "nt"
    """A port given with ``--port`` works again right after a restart."""
    request_queue_size = 64

    def __init__(self, port: int, *, pages: Path | None = None) -> None:
        super().__init__(port, _Handler)
        self.token = secrets.token_urlsafe(SECRET_BYTES)
        self.pages = pages or built_pages()
        self.api: Api
        self.views: Views
        self.files: FilesServer
        self.hub: Hub
        self._codes: dict[str, float] = {}
        self._lock = threading.Lock()

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError | TimeoutError):
            log.error("a request failed", exc_info=True)

    @property
    def policy(self) -> str:
        return POLICY.format(files=self.files.origin)

    @property
    def url(self) -> str:
        """The address for a person. Whoever has it can use the interface."""
        return f"{self.origin}/#token={self.token}"

    def browser_url(self) -> str:
        """The address to start a browser with: the command line of a process is no secret on
        the computer, so it has a code that works once and for a short time."""
        code = secrets.token_urlsafe(SECRET_BYTES)
        with self._lock:
            self._codes[code] = time.monotonic() + CODE_LIFE
        return f"{self.origin}/#code={code}"

    def exchange(self, code: str) -> str | None:
        """The token for a one-time code."""
        with self._lock:
            found = [one for one in self._codes if hmac.compare_digest(one.encode(), code.encode())]
            until = self._codes.pop(found[0]) if found else 0.0
        return self.token if time.monotonic() < until else None

    def knows(self, authorization: str | None) -> bool:
        scheme, _, token = (authorization or "").partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            token.strip().encode(), self.token.encode()
        )

    def page(self, path: str) -> Answer | None:
        """A file of the pages. A path without a file and a suffix is a screen of the
        interface, which finds its way in ``index.html``."""
        root = self.pages.resolve()
        name = path.removeprefix("/") or "index.html"
        if "\0" in name:
            return None
        found = (root / name).resolve()
        if not found.is_relative_to(root) or not found.is_file():
            if Path(name).suffix and name != "index.html":
                return None
            found = root / "index.html"
        if not found.is_file():
            language = self.api.language
            text = html.escape(NO_PAGES_TEXT[language])
            return Answer(NO_PAGES.format(language=language, text=text))
        mime = TYPES.get(found.suffix.lower(), "application/octet-stream")
        return Answer(found, mime)


class _Sent:
    """The body of a request that is a file: it may be larger than the memory."""

    def __init__(self, stream: BufferedIOBase, length: int) -> None:
        self.stream = stream
        self.length = length
        self.left = length

    def read(self) -> bytes:
        if self.left == 0:
            return b""
        try:
            data = self.stream.read(min(self.left, FILE_CHUNK))
        except TimeoutError:
            data = b""
        if not data:
            raise ConnectionResetError("the page stopped to send the file")
        self.left -= len(data)
        return data

    def skip(self) -> None:
        """Read what is left: a browser does not take an answer while it sends."""
        while self.read():
            pass

    def refuse(self) -> bool:
        """Whether the connection may go on after a refusal. Nobody sends gigabytes for it."""
        if self.left <= MAX_BODY:
            self.skip()
        return self.left == 0


class _Handler(LocalHandler):
    def do_GET(self) -> None:
        self._route()

    def do_HEAD(self) -> None:
        self._route()

    def do_POST(self) -> None:
        self._route()

    def do_PUT(self) -> None:
        self._route()

    def do_PATCH(self) -> None:
        self._route()

    def do_DELETE(self) -> None:
        self._route()

    @property
    def _interface(self) -> InterfaceServer:
        return cast(InterfaceServer, self.server)

    def _route(self) -> None:
        self._started = False
        path, _, query = self.path.partition("?")
        if routes.takes_file(self.command, path):
            length = self._length(None)
            if length is not None:
                sent = _Sent(self.rfile, length)
                if self._is_ours():
                    self._api(path, query, sent)
                elif not sent.refuse():
                    self.close_connection = True
            return
        length = self._length(MAX_BODY)
        if length is None:
            return
        body = self.rfile.read(length)
        if not self._is_ours():
            return
        if path.startswith("/api/"):
            self._api(path, query, body)
            return
        if self.command not in ("GET", "HEAD"):
            self._error(405, "only the API takes this method")
            return
        if path.startswith(VIEW_PREFIX):
            self._view(path, query)
            return
        self._reply(lambda: self._interface.page(unquote(path)))

    def _length(self, most: int | None) -> int | None:
        """The length of the body; None after an error, which also ends the connection: what was
        not read must not be taken for the next request."""
        lengths = set(self.headers.get_all("Content-Length") or ())
        length = lengths.pop() if lengths else "0"
        if self.headers.get("Transfer-Encoding") or lengths or not length.isascii():
            status, message = 411, "a request needs one Content-Length"
        elif not length.isdigit():
            status, message = 400, "Content-Length is not a number"
        elif len(length) > 15 or (most is not None and int(length) > most):
            status, message = 413, f"a request is at most {most or 10**15} bytes long"
        else:
            return int(length)
        self._error(status, message, {"Connection": "close"})
        return None

    def _view(self, path: str, query: str) -> None:
        rest = path.removeprefix(VIEW_PREFIX).partition("/")[2]
        request = Request(
            unquote(rest),
            query,
            head=self.command == "HEAD",
            has_range="Range" in self.headers,
            service_worker="Service-Worker" in self.headers,
        )

        def make() -> Answer | None:
            found = self._interface.views.answer(path, request)
            if found is None:
                return None
            answer, policy = found
            if answer is None:
                return None
            headers = {"Content-Security-Policy": policy, **answer.headers}
            return Answer(answer.body, answer.mime, headers, answer.size)

        self._reply(make)

    def _api(self, path: str, query: str, body: bytes | _Sent) -> None:
        try:
            if path in (routes.EVENTS_PATH, routes.OPENAPI_PATH):
                if self.command != "GET":
                    raise ApiError(405, "invalid_request", f"{path} takes GET")
                self._check_token()
                if path == routes.EVENTS_PATH:
                    self._events()
                else:
                    self._json(200, json.dumps(routes.openapi(), ensure_ascii=False))
                return
            if not path.startswith(f"{routes.PREFIX}/"):
                raise ApiError(404, "not_found", f"no such path: {path}")
            route, parameters = routes.find(self.command, path.removeprefix(routes.PREFIX))
            if route.token:
                self._check_token()
            arguments: dict[str, Any] = dict(parameters)
            if route.query is not None:
                arguments["query"] = route.query.model_validate(dict(parse_qsl(query)))
            if isinstance(body, _Sent):
                arguments["body"] = body
            elif route.body is not None:
                arguments["body"] = self._model(route.body, body)
            api = self._interface.api
            if route.storage:
                api.ready()
            text = route.call(api, **arguments).model_dump_json()
        except ConnectionError:
            raise
        except Exception as exc:
            if self._started:
                raise
            status, failure = failure_of(exc)
            extra = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
            if isinstance(body, _Sent):
                if status != 401:
                    body.skip()
                elif not body.refuse():
                    extra["Connection"] = "close"
            self._json(status, error_document(failure), extra)
            return
        self._json(route.status, text)

    def _check_token(self) -> None:
        if not self._interface.knows(self.headers.get("Authorization")):
            raise ApiError(
                401, "unauthorized", "the token of this run of maruvan serve is missing or wrong"
            )

    def _model(self, model: type[BaseModel], body: bytes) -> BaseModel:
        if not body:
            return model.model_validate({})
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "invalid_request", "the body of a request is application/json")
        return model.model_validate_json(body)

    def _json(self, status: int, text: str, headers: dict[str, str] | None = None) -> None:
        data = text.encode()
        self._head(
            status, "application/json", {**(headers or {}), "Content-Length": str(len(data))}
        )
        if self.command != "HEAD":
            self.wfile.write(data)

    def _events(self) -> None:
        hub = self._interface.hub
        stream = hub.open()
        if stream is None:
            raise ApiError(503, "busy", "too many pages listen to events")
        try:
            self._head(200, "text/event-stream", {"Connection": "close"})
            for chunk in stream.chunks():
                self.wfile.write(chunk)
        finally:
            hub.leave(stream)
