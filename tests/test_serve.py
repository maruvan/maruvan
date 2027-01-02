"""``maruvan serve`` (FR-UI-02, FR-UI-04, FR-UI-05, FR-PRJ-07, ADR-0039): who may ask the server,
what the API gives, live events, the queue inside the server and captures opened from it."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import insert
from typer.testing import CliRunner

from browser_fixture import browser_available, open_browser
from http_server import FILE_BODY, serve
from maruvan_cli import serve as serve_module
from maruvan_cli.app import app
from maruvan_cli.logfile import logging_to_file
from maruvan_cli.serve import Interface
from maruvan_cli.serve import detections as detections_module
from maruvan_cli.serve import events as events_module
from maruvan_cli.serve import server as server_module
from maruvan_cli.serve import views as views_module
from maruvan_cli.serve.routes import ROUTES, openapi
from maruvan_core import viewer as viewer_module
from maruvan_core.catalog import Catalog, JobRecorder, get_job, list_jobs, request_cancel
from maruvan_core.catalog.schema import captures, job_events, jobs, projects
from maruvan_core.exitcodes import ExitCode
from maruvan_core.export import iter_entities
from maruvan_core.languages import LANGUAGES
from maruvan_core.settings import settings_path
from test_view import _Site
from windows import make_link, unplugs

runner = CliRunner()
needs_browser = pytest.mark.skipif(not browser_available(), reason="no browser for Playwright")
Answer = tuple[int, dict[str, Any]]


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture(scope="module")
def website() -> Iterator[str]:
    """A small website of two pages."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.pages = {  # type: ignore[attr-defined]
        "/": (
            "text/html",
            "<title>Lighthouse</title><h1>Lighthouse</h1><a href='/keeper.html'>keeper</a>",
        ),
        "/keeper.html": ("text/html", "<title>Keeper</title><h1>Keeper</h1>"),
    }
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    return tmp_path / "storage"


@pytest.fixture
def interface(storage: Path) -> Iterator[Interface]:
    with Interface(storage, verify_every=0) as running:
        yield running


def send(
    interface: Interface,
    method: str,
    path: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
) -> tuple[http.client.HTTPResponse, bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", interface.server.server_port, timeout=30)
    data = body if isinstance(body, bytes | None) else json.dumps(body).encode()
    try:
        connection.request(method, path, data, headers or {})
        response = connection.getresponse()
        return response, response.read()
    finally:
        connection.close()


def ask(interface: Interface, method: str, path: str, body: Any = None) -> Answer:
    """A request of the page: with the token and, for one with a body, the origin."""
    headers = {"Authorization": f"Bearer {interface.server.token}"}
    if method != "GET":
        headers["Origin"] = interface.server.origin
    if body is not None:
        headers["Content-Type"] = "application/json"
    response, data = send(interface, method, f"/api/v1{path}", body, headers)
    assert response.headers["Content-Type"] == "application/json"
    return response.status, json.loads(data)


def wait_for[T](look: Callable[[], T | None], what: str, seconds: float = 30) -> T:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = look()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"timed out: {what}")


def detected(
    interface: Interface, url: str, language: str = "en", **options: Any
) -> dict[str, Any]:
    status, started = ask(interface, "POST", "/detect", {"url": url, **options})
    assert status == 202, started
    path = f"/detect/{started['detection_id']}?language={language}"

    def done() -> dict[str, Any] | None:
        document = ask(interface, "GET", path)[1]
        return document if document["state"] != "running" else None

    return wait_for(done, "the detection")


def order(detection: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """The request for a project with the recommended strategy."""
    candidate = detection["result"]["candidates"][0]
    return {
        "detection_id": detection["detection_id"],
        "candidate_id": candidate["candidate_id"],
        "strategy_id": candidate["strategies"][0]["strategy_id"],
        **fields,
    }


def finished(interface: Interface, job_id: str) -> dict[str, Any]:
    def done() -> dict[str, Any] | None:
        job = ask(interface, "GET", f"/jobs/{job_id}")[1]["job"]
        return job if job["state"] not in ("queued", "running") else None

    return wait_for(done, f"the end of {job_id}")


def save(interface: Interface, url: str, **fields: Any) -> dict[str, Any]:
    """Save a link as the page does; the finished job."""
    status, created = ask(interface, "POST", "/projects", order(detected(interface, url), **fields))
    assert status == 201 and created["job"], created
    return finished(interface, created["job"]["job_id"])


def queue_slow(storage: Path, folder: Path, base_url: str) -> str:
    """Queue a capture that does not end by itself for ten seconds; its job."""
    path = folder / "slow.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: slow\ntitle: Slow\ndescription: A file.\n'
        f"target:\n  url: {base_url}/crw/slowbody\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    queued = runner.invoke(app, ["run", str(path), "--queue", "--storage", str(storage), "--json"])
    assert queued.exit_code == 0, queued.output
    return str(json.loads(queued.stdout)["job_id"])


class Events:
    """The event stream as a page reads it."""

    def __init__(self, interface: Interface) -> None:
        self.seen: list[tuple[str, dict[str, Any]]] = []
        self.ended = False
        self.socket = http.client.HTTPConnection(
            "127.0.0.1", interface.server.server_port, timeout=60
        )
        self.socket.request(
            "GET", "/api/v1/events", headers={"Authorization": f"Bearer {interface.server.token}"}
        )
        self.answer = self.socket.getresponse()
        assert self.answer.status == 200
        assert self.answer.headers["Content-Type"] == "text/event-stream"
        threading.Thread(target=self._read, daemon=True).start()
        self.wait("ready")

    def _read(self) -> None:
        name = ""
        try:
            for raw in self.answer:
                line = raw.decode().rstrip("\n")
                if line.startswith("event: "):
                    name = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    self.seen.append((name, json.loads(line.removeprefix("data: "))))
        except (OSError, ValueError, AttributeError):
            pass  # the test closed it
        self.ended = True

    def of(self, name: str) -> list[dict[str, Any]]:
        return [data for one, data in list(self.seen) if one == name]

    def wait(self, name: str, **fields: Any) -> dict[str, Any]:
        def look() -> list[dict[str, Any]]:
            return [
                data
                for data in self.of(name)
                if all(data.get(key) == value for key, value in fields.items())
            ]

        try:
            return wait_for(look, f"{name} {fields}")[0]
        except AssertionError as exc:
            raise AssertionError(f"{exc}; seen {self.seen}") from None


@contextmanager
def listening(interface: Interface) -> Iterator[Events]:
    events = Events(interface)
    try:
        yield events
    finally:
        events.socket.close()


# --- who may ask (NFR-SEC-01, NFR-SEC-02) -------------------------------------------------


def test_nfr_sec_01_api_wants_the_token_the_host_and_the_origin(interface: Interface) -> None:
    server = interface.server
    assert server.socket.getsockname()[0] == "127.0.0.1"
    good = {"Authorization": f"Bearer {server.token}"}
    response, _ = send(interface, "GET", "/api/v1/status", headers=good)
    assert response.status == 200
    assert "Access-Control-Allow-Origin" not in response.headers
    assert "Set-Cookie" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"
    for wrong in ({}, {"Authorization": "Bearer x"}, {"Authorization": f"Basic {server.token}"},
                  {"Cookie": f"token={server.token}"}):  # fmt: skip
        for path in ("/api/v1/status", "/api/v1/events", "/api/v1/openapi.json", "/api/v1/jobs"):
            response, body = send(interface, "GET", path, headers=wrong)
            assert response.status == 401
            assert json.loads(body)["error"]["code"] == "unauthorized"
    for host in ("evil.example", f"localhost:{server.server_port}", "127.0.0.1"):
        assert send(interface, "GET", "/", headers={"Host": host})[0].status == 421
        assert (
            send(interface, "GET", "/api/v1/status", headers={**good, "Host": host})[0].status
            == 421
        )
    for origin in ("https://evil.example", "null", f"http://127.0.0.1:{server.server_port + 1}"):
        headers = {**good, "Origin": origin}
        assert send(interface, "GET", "/api/v1/status", headers=headers)[0].status == 403
        assert send(interface, "OPTIONS", "/api/v1/status", headers=headers)[0].status == 501
    # a token in the address is not a token: addresses end up in logs and histories
    assert send(interface, "GET", f"/api/v1/status?token={server.token}")[0].status == 401


def test_nfr_sec_01_code_for_the_browser_works_once(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = interface.server
    code = server.browser_url().partition("#code=")[2]
    assert server.token not in server.browser_url()
    assert ask(interface, "POST", "/session", {"code": code + "x"})[0] == 401
    status, session = ask(interface, "POST", "/session", {"code": code})
    assert (status, session) == (200, {"token": server.token})
    assert ask(interface, "POST", "/session", {"code": code})[0] == 401
    monkeypatch.setattr(server_module, "CODE_LIFE", -1.0)
    late = server.browser_url().partition("#code=")[2]
    assert ask(interface, "POST", "/session", {"code": late})[0] == 401
    # another page of the browser cannot use one either
    monkeypatch.undo()
    code = server.browser_url().partition("#code=")[2]
    headers = {"Origin": "https://evil.example", "Content-Type": "application/json"}
    assert send(interface, "POST", "/api/v1/session", {"code": code}, headers)[0].status == 403


def test_requests_that_are_not_valid(interface: Interface) -> None:
    good = {"Authorization": f"Bearer {interface.server.token}"}
    typed = {**good, "Content-Type": "application/json"}
    detect = "/api/v1/detect"
    assert send(interface, "POST", detect, {"url": "x"}, good)[0].status == 415
    assert send(interface, "POST", detect, b"{", typed)[0].status == 422
    status, document = ask(interface, "POST", "/detect", {"url": "http://a.test/", "speed": 9})
    assert status == 422 and document["error"]["code"] == "invalid_request"
    assert document["error"]["problems"][0]["path"] == "speed"
    assert ask(interface, "GET", "/jobs?limit=100000")[0] == 422
    assert ask(interface, "GET", "/jobs?colour=red")[0] == 422
    assert ask(interface, "GET", "/jobs?cursor=job_none")[0] == 400
    assert ask(interface, "GET", "/projects?cursor=x")[0] == 400
    for path in ("/projects/prj_x", "/captures/cap_x", "/jobs/job_x", "/detect/det_x", "/nothing"):
        status, document = ask(interface, "GET", path)
        assert (status, document["error"]["code"]) == (404, "not_found"), path
    assert ask(interface, "DELETE", "/jobs")[0] == 405
    assert ask(interface, "POST", "/jobs/job_x/pause")[0] == 404
    # a body that is not read ends the connection, so it cannot be taken for a request
    for headers in ({"Content-Length": "9999999"}, {"Transfer-Encoding": "chunked"}):
        with socket.create_connection(("127.0.0.1", interface.server.server_port), 10) as raw:
            lines = [f"POST {detect} HTTP/1.1", f"Host: 127.0.0.1:{interface.server.server_port}"]
            lines += [f"{name}: {value}" for name, value in {**typed, **headers}.items()]
            raw.sendall(("\r\n".join(lines) + "\r\n\r\nGET / HTTP/1.1\r\n\r\n").encode())
            answer = b"".join(iter(lambda: raw.recv(4096), b""))
        assert answer.startswith((b"HTTP/1.1 413", b"HTTP/1.1 411"))
        assert answer.count(b"HTTP/1.1") == 1


def test_pages_of_the_interface(tmp_path: Path) -> None:
    pages = tmp_path / "pages"
    (pages / "assets").mkdir(parents=True)
    (pages / "index.html").write_text("<title>pages</title>", encoding="utf-8")
    (pages / "assets" / "app.js").write_text("1;", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    make_link(pages / "link.txt", tmp_path / "secret.txt")
    with Interface(tmp_path / "storage", pages=pages, verify_every=0) as interface:
        for path in ("/", "/index.html", "/jobs", "/library/x"):  # screens of the interface
            response, body = send(interface, "GET", path)
            assert (response.status, body) == (200, b"<title>pages</title>"), path
            policy = response.headers["Content-Security-Policy"]
            assert policy.startswith("default-src 'self';")
            assert "frame-src 'self'" in policy and "frame-ancestors 'none'" in policy
        response, body = send(interface, "GET", "/assets/app.js")
        assert response.headers["Content-Type"].startswith("text/javascript") and body == b"1;"
        for path in ("/none.js", "/../secret.txt", "/%2e%2e/secret.txt", "/link.txt", "/%00"):
            response, body = send(interface, "GET", path)
            assert response.status == 404 and b"secret" not in body, path
        assert send(interface, "POST", "/")[0].status == 405


def test_without_built_pages_the_server_says_so(interface: Interface, tmp_path: Path) -> None:
    interface.server.pages = tmp_path / "none"
    response, body = send(interface, "GET", "/")
    assert response.status == 200 and b"The server works" in body
    assert ask(interface, "POST", "/preferences", {"language": "ru"})[0] == 200
    assert "Сервер работает" in send(interface, "GET", "/")[1].decode()
    assert ask(interface, "POST", "/preferences", {"language": "hy"})[0] == 200
    page = send(interface, "GET", "/")[1].decode()
    assert '<html lang="hy">' in page and "Սերվերն աշխատում է" in page


def test_openapi_describes_every_path(interface: Interface) -> None:
    status, document = ask(interface, "GET", "/openapi.json")
    assert status == 200 and document == json.loads(json.dumps(openapi()))
    assert document["openapi"] == "3.1.0"
    described = {
        (method.upper(), path) for path, item in document["paths"].items() for method in item
    }
    assert described == {(r.method, r.path) for r in ROUTES} | {("GET", "/events")}
    schemas = document["components"]["schemas"]
    for name, schema in schemas.items():
        Draft202012Validator.check_schema(schema)
        assert schema["type"] == "object", name
    names = set()

    def references(item: Any) -> None:
        if isinstance(item, dict):
            if "$ref" in item:
                names.add(item["$ref"])
            for value in item.values():
                references(value)
        elif isinstance(item, list):
            for value in item:
                references(value)

    references(document)
    assert names == {f"#/components/schemas/{name}" for name in schemas}
    assert all(op["summary"] for item in document["paths"].values() for op in item.values())
    ids = [op["operationId"] for item in document["paths"].values() for op in item.values()]
    assert len(ids) == len(set(ids))


# --- saving a link ------------------------------------------------------------------------


def test_fr_prj_07_a_link_is_saved_as_the_commands_do(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str
) -> None:
    url = f"{base_url}/file.bin"
    with listening(interface) as events:
        detection = detected(interface, url, language="ru")
        events.wait("detect.finished", detection_id=detection["detection_id"], state="done")
        (candidate,) = detection["result"]["candidates"]
        assert detection["result"]["language"] == "ru"
        draft = detection["drafts"][candidate["candidate_id"]]
        assert draft["name"] and draft["description"] == f"Файл по ссылке: {url}."
        # the user changed the language while looking at the result (FR-UI-06)
        path = f"/detect/{detection['detection_id']}?language=en"
        english = ask(interface, "GET", path)[1]
        (same,) = english["result"]["candidates"]
        assert same["candidate_id"] == candidate["candidate_id"]
        assert same["strategies"][0]["pros"] != candidate["strategies"][0]["pros"]
        assert english["drafts"][same["candidate_id"]]["description"] == f"File by URL: {url}."
        status, created = ask(
            interface, "POST", "/projects",
            order(detection, name="report", title="Отчёт", description="Файл.", collection="docs"),
        )  # fmt: skip
        assert status == 201 and created["problems"] == [] and created["run_error"] is None
        project, job = created["project"], created["job"]
        assert (project["name"], project["collection"], project["title"]) == (
            "report",
            "docs",
            "Отчёт",
        )
        assert job["state"] == "queued" and job["project_title"] == "Отчёт"
        events.wait("job.state", job_id=job["job_id"], state="running")
        done = events.wait("job.state", job_id=job["job_id"], state="completed")
        found = events.wait("capture.finished", job_id=job["job_id"])
        assert found["capture_id"] == done["capture_id"]
        events.wait("project.updated", project_id=project["project_id"])
        assert "run started" in str(events.of("job.log"))
    # the page that got the event finds the capture at once
    status, capture = ask(interface, "GET", f"/captures/{done['capture_id']}")
    assert status == 200 and capture["status"] == "complete" and capture["url"] == url
    assert capture["project_title"] == "Отчёт" and capture["collection"] == "docs"
    assert capture["files"] > 0 and "artifacts" not in capture["manifest"]
    assert capture["manifest"]["strategy"]["id"] == "file.http"
    assert capture["manifest_sha256"] in capture["citation"]["text"]
    assert capture["citation"]["bibtex"].startswith("@misc{cap_")
    assert capture["integrity"] is None and capture["personal_data"] == []
    status, detail = ask(interface, "GET", f"/projects/{project['project_id']}")
    assert detail["description"] == "Файл." and detail["unfinished"] is None
    assert [c["capture_id"] for c in detail["captures"]] == [done["capture_id"]]
    assert detail["job"] is None

    # the same through the commands: the project file and the saved file are the same
    out = tmp_path / "report.yaml"
    made = runner.invoke(app, [
        "project", "new", url, "--name", "report", "--title", "Отчёт", "--description", "Файл.",
        "--collection", "docs", "--policy", "recommended", "-o", str(out),
    ])  # fmt: skip
    assert made.exit_code == 0, made.output
    folder = Path(detail["folder"])
    stored = (folder / "project.yaml").read_text(encoding="utf-8")

    def content(text: str) -> list[str]:
        return [line for line in text.splitlines() if not line.startswith(("#", "id:"))]

    assert content(stored) == content(out.read_text(encoding="utf-8"))
    assert "Created by `maruvan serve`" in stored
    ran = runner.invoke(app, ["run", str(out), "--storage", str(tmp_path / "other"), "--json"])
    assert ran.exit_code == 0, ran.output
    of_command, of_page = (
        [(e["kind"], e["native_id"], e["title"], e["file"]) for e in iter_entities(Path(path))]
        for path in (json.loads(ran.stdout)["capture"], capture["folder"])
    )
    assert of_command == of_page and len(of_page) == 1
    (saved,) = (Path(capture["folder"]) / "data" / "files").iterdir()
    assert saved.read_bytes() == FILE_BODY


def test_a_name_that_is_taken(interface: Interface, storage: Path, base_url: str) -> None:
    detection = detected(interface, f"{base_url}/plain/data.csv")
    request = order(detection, name="data", run=False)
    status, created = ask(interface, "POST", "/projects", request)
    assert status == 201 and created["job"] is None
    project_id = created["project"]["project_id"]
    status, document = ask(interface, "POST", "/projects", request)
    error = document["error"]
    assert (status, error["code"]) == (409, "project_exists")
    assert error["details"] == {
        "collection": "default", "name": "data", "project_id": project_id, "free_name": "data-2",
    }  # fmt: skip
    assert ask(interface, "POST", "/projects", {**request, "name": "data-2"})[0] == 201
    # the former name of a renamed project leads to it, not to a new project
    renamed = runner.invoke(
        app, ["project", "rename", "data", "numbers", "--storage", str(storage), "--json"]
    )
    assert renamed.exit_code == 0, renamed.output
    status, document = ask(interface, "POST", "/projects", request)
    assert status == 409 and "renamed to numbers" in document["error"]["message"]
    assert document["error"]["details"]["free_name"] == "data-3"
    # it was not run yet: the page can do it now
    status, started = ask(interface, "POST", f"/projects/{project_id}/run", {})
    assert status == 202 and started["job"]["project"] == "numbers"
    assert finished(interface, started["job"]["job_id"])["state"] == "completed"


def test_a_project_that_is_not_valid_is_not_stored(
    interface: Interface, storage: Path, base_url: str
) -> None:
    detection = detected(interface, f"{base_url}/plain/data.csv")
    status, document = ask(interface, "POST", "/projects", order(detection, options={"speed": 9}))
    assert (status, document["error"]["code"]) == (422, "invalid")
    assert document["error"]["problems"][0]["path"] == "strategy.options.speed"
    status, document = ask(interface, "POST", "/projects", order(detection, name="../up"))
    assert status == 422 and document["error"]["problems"][0]["path"] == "name"
    status, document = ask(interface, "POST", "/projects", order(detection, collection="../up"))
    assert status == 422 and document["error"]["problems"][0]["path"] == "collection"
    for field in ("candidate_id", "strategy_id", "detection_id"):
        assert ask(interface, "POST", "/projects", {**order(detection), field: "none"})[0] in (
            400,
            404,
        )
    assert not (storage / "collections").exists()
    assert ask(interface, "GET", "/projects")[1]["projects"] == []


def test_a_project_whose_capture_cannot_start_stays(
    interface: Interface, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from maruvan_cli.serve import api as api_module
    from maruvan_core.runner import RunResult

    detection = detected(interface, f"{base_url}/plain/data.csv")
    refused = RunResult(4, "a login is missing", error_class="access")
    monkeypatch.setattr(api_module, "run_project", lambda request: refused)
    status, created = ask(interface, "POST", "/projects", order(detection, name="data"))
    assert status == 201 and created["job"] is None
    assert created["run_error"]["code"] == "access"
    status, document = ask(
        interface, "POST", f"/projects/{created['project']['project_id']}/run", {}
    )
    assert (status, document["error"]["message"]) == (422, "a login is missing")


def test_fr_ui_02_a_detection_is_cancelled(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = threading.Event()

    async def slow(url: str, languages: Any, **options: Any) -> dict[str, Any]:
        import asyncio

        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()
        return {}

    monkeypatch.setattr(detections_module, "detect_in", slow)
    with listening(interface) as events:
        ids = []
        for _ in range(detections_module.RUNNING):
            status, started = ask(interface, "POST", "/detect", {"url": "http://slow.test/"})
            assert (status, started["state"]) == (202, "running")
            ids.append(started["detection_id"])
        status, document = ask(interface, "POST", "/detect", {"url": "http://slow.test/"})
        assert (status, document["error"]["code"]) == (429, "busy")
        status, cancelled = ask(interface, "DELETE", f"/detect/{ids[0]}")
        assert (status, cancelled["state"]) == (200, "cancelled")
        assert stopped.wait(5)
        events.wait("detect.finished", detection_id=ids[0], state="cancelled")
        assert ask(interface, "GET", f"/detect/{ids[0]}")[1]["result"] is None
        assert ask(interface, "POST", "/detect", {"url": "http://slow.test/"})[0] == 202


def test_fr_ui_10_a_detection_that_fails_says_why(
    interface: Interface, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, document = ask(interface, "POST", "/detect", {"url": "https://"})
    assert (status, document["error"]["code"]) == (400, "usage")
    # a page that is not there is an answer, not an error
    missing = detected(interface, f"{base_url}/missing")
    assert missing["state"] == "done" and missing["result"]["availability"] == "not_found"

    async def broken(url: str, languages: Any, **options: Any) -> dict[str, Any]:
        raise RuntimeError("private details")

    monkeypatch.setattr(detections_module, "detect_in", broken)
    failed = detected(interface, f"{base_url}/file.bin")
    assert failed["state"] == "failed" and failed["error"]["code"] == "error"
    assert "private" not in failed["error"]["message"]


# --- jobs ---------------------------------------------------------------------------------


def test_fr_job_14_a_job_is_paused_resumed_and_cancelled(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str
) -> None:
    with listening(interface) as events:
        job_id = queue_slow(storage, tmp_path, base_url)
        project_id = ask(interface, "GET", f"/jobs/{job_id}")[1]["job"]["project_id"]
        events.wait("job.log", job_id=job_id, event="log")
        status, document = ask(interface, "POST", f"/projects/{project_id}/run", {})
        assert (status, document["error"]["code"]) == (409, "job_open")
        assert document["error"]["details"] == {"job_id": job_id}
        jobs = ask(interface, "GET", "/jobs?group=open")[1]["jobs"]
        assert [job["job_id"] for job in jobs] == [job_id]
        started = time.monotonic()
        status, paused = ask(interface, "POST", f"/jobs/{job_id}/pause")
        assert status == 200 and paused["job"]["stopping"] == "pause"
        events.wait("job.awaiting_input", job_id=job_id, state="paused")
        assert time.monotonic() - started < 8  # not the ten seconds of a heartbeat
        assert ask(interface, "GET", "/jobs?group=open")[1]["jobs"] == []
        jobs = ask(interface, "GET", "/jobs?group=attention")[1]["jobs"]
        assert [job["state"] for job in jobs] == ["paused"]
        (item,) = ask(interface, "GET", "/projects")[1]["projects"]
        assert item["job"] == {"job_id": job_id, "state": "paused"}
        assert ask(interface, "POST", f"/jobs/{job_id}/pause")[0] == 409
        status, resumed = ask(interface, "POST", f"/jobs/{job_id}/resume")
        assert status == 200 and resumed["job"]["state"] == "queued"
        events.wait("job.state", job_id=job_id, state="running", attempts=2)
        assert ask(interface, "POST", f"/jobs/{job_id}/cancel", {"discard": True})[0] == 200
        assert finished(interface, job_id)["state"] == "cancelled"
    jobs = ask(interface, "GET", "/jobs?group=finished")[1]["jobs"]
    assert [job["job_id"] for job in jobs] == [job_id]
    status, detail = ask(interface, "GET", f"/jobs/{job_id}?limit=3")
    assert len(detail["events"]) == 3
    seqs = [event["seq"] for event in detail["events"]]
    assert seqs == sorted(seqs)
    status, rest = ask(interface, "GET", f"/jobs/{job_id}?after={seqs[0]}")
    assert [event["seq"] for event in rest["events"]] == seqs[1:]


def test_fr_ui_13_what_a_cancel_throws_away_is_measured_and_goes_to_the_trash(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str
) -> None:
    """Also for a paused job, which has no run that could move its capture."""
    with listening(interface) as events:
        job_id = queue_slow(storage, tmp_path, base_url)
        events.wait("job.log", job_id=job_id, event="log")
        ask(interface, "POST", f"/jobs/{job_id}/pause")
        events.wait("job.awaiting_input", job_id=job_id, state="paused")
    (partial,) = storage.rglob("captures/*.partial")
    size = sum(path.stat().st_size for path in partial.rglob("*") if path.is_file())
    assert size > 0
    assert ask(interface, "GET", f"/jobs/{job_id}")[1]["saved_bytes"] is None  # not counted unasked
    assert ask(interface, "GET", f"/jobs/{job_id}?saved=true")[1]["saved_bytes"] == size
    status, cancelled = ask(interface, "POST", f"/jobs/{job_id}/cancel", {"discard": True})
    assert status == 200 and cancelled["job"]["state"] == "cancelled"
    assert not partial.exists()
    assert len(list((storage / "trash").iterdir())) == 1
    assert ask(interface, "GET", f"/jobs/{job_id}?saved=true")[1]["saved_bytes"] == 0


def limited(website: str, **more: Any) -> str:
    """A project file for the website that stops after its first page."""
    options = {"max_pages": 1, "use_sitemaps": False, **more}
    return json.dumps(
        {
            "maruvan": "1.0",
            "kind": "project",
            "name": "lighthouse",
            "title": "Lighthouse",
            "description": "A small site.",
            "target": {"url": website, "type": "website", "scope": "site"},
            "strategy": {"id": "web.site.http", "options": options},
            "network": {"per_host_rps": 100},
        }
    )


def test_fr_job_16_a_limit_is_raised_from_the_interface(
    interface: Interface, storage: Path, tmp_path: Path, website: str
) -> None:
    path = tmp_path / "site.json"
    path.write_text(limited(website), encoding="utf-8")
    queued = runner.invoke(app, ["run", str(path), "--queue", "--storage", str(storage), "--json"])
    job_id = json.loads(queued.stdout)["job_id"]
    assert finished(interface, job_id)["state"] == "awaiting_input"
    detail = ask(interface, "GET", f"/jobs/{job_id}")[1]
    assert detail["limit"] == {"option": "max_pages", "kind": "count", "value": 1}
    first = ask(interface, "GET", f"/captures/{detail['job']['capture_id']}")[1]
    assert first["status"] == "partial" and first["stats"]["entities"]["page"] == 1

    resume = f"/jobs/{job_id}/resume"
    status, refused = ask(interface, "POST", resume, {"limit": 1})
    assert status == 400 and "must be higher" in refused["error"]["message"]
    assert ask(interface, "POST", resume, {"limit": "many"})[0] == 400
    assert ask(interface, "GET", f"/jobs/{job_id}")[1]["job"]["state"] == "awaiting_input"
    status, resumed = ask(interface, "POST", resume, {"limit": 50})
    assert status == 200 and resumed["job"]["state"] == "queued"
    done = finished(interface, job_id)
    assert done["state"] == "completed", done
    # it went on from the first capture, and the user's own file stays as it was
    second = ask(interface, "GET", f"/captures/{done['capture_id']}")[1]
    assert second["status"] == "complete" and second["stats"]["entities"]["page"] == 2
    assert second["coverage"]["continues"]["capture_id"] == first["capture_id"]
    assert json.loads(path.read_text(encoding="utf-8"))["strategy"]["options"]["max_pages"] == 1
    options = ask(interface, "GET", f"/projects/{done['project_id']}")[1]["options"]
    assert options["max_pages"] == 50 and options["continue_partial"] is True
    status, late = ask(interface, "POST", resume, {"limit": 60})
    assert status == 409 and "does not wait at a limit" in late["error"]["message"]


def test_fr_ui_06_fr_ui_07_the_language_and_the_theme_are_kept(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the settings file: the next run has another address, where a browser keeps nothing."""
    monkeypatch.setattr("maruvan_cli.serve.api.locale_language", lambda: "ru")
    status = ask(interface, "GET", "/status")[1]
    assert (status["language"], status["theme"]) == ("ru", "system")
    settings_path().parent.mkdir(parents=True, exist_ok=True)
    settings_path().write_text("# mine\nstorage: /disk\n", encoding="utf-8")
    assert ask(interface, "POST", "/preferences", {"theme": "dark"}) == (
        200,
        {"language": "ru", "theme": "dark"},
    )
    assert ask(interface, "POST", "/preferences", {"language": "en"})[1]["theme"] == "dark"
    status = ask(interface, "GET", "/status")[1]
    assert (status["language"], status["theme"]) == ("en", "dark")
    text = settings_path().read_text(encoding="utf-8")
    assert text == '# mine\nstorage: /disk\ntheme: "dark"\nlanguage: "en"\n'
    for language in LANGUAGES:
        assert ask(interface, "POST", "/preferences", {"language": language})[0] == 200
        assert ask(interface, "GET", "/status")[1]["language"] == language
    assert ask(interface, "POST", "/preferences", {"language": "it"})[0] == 422
    assert ask(interface, "POST", "/preferences", {"theme": "pink"})[0] == 422
    # a file broken by hand does not close the interface, but it is not overwritten either
    settings_path().write_text("theme: [\n", encoding="utf-8")
    assert ask(interface, "GET", "/status")[1]["theme"] == "system"
    assert ask(interface, "POST", "/preferences", {"theme": "dark"})[0] == 400
    assert settings_path().read_text(encoding="utf-8") == "theme: [\n"


def test_fr_ui_05_progress_is_live(storage: Path) -> None:
    """A job shows its progress every second, though its journal keeps one line in five; and it
    sees a cancel between two heartbeats."""
    with (
        Interface(storage, verify_every=0) as interface,
        listening(interface) as events,
        Catalog.open(storage) as catalog,
    ):
        stop = threading.Event()
        job = JobRecorder.start(
            catalog, project_id="prj_a", project_name="a", collection="default",
            on_cancel=stop.set,
        )  # fmt: skip
        shown: list[int] = []
        for done in range(1, 31):
            job({"event": "progress", "phase": "crawl", "done": done})
            time.sleep(0.1)
            progress = get_job(catalog, job.job_id)["progress"]
            if progress and (not shown or shown[-1] != progress["done"]):
                shown.append(progress["done"])
        assert 3 <= len(shown) <= 5, shown
        kept = [e for e in get_job(catalog, job.job_id)["events"] if e["event"] == "progress"]
        assert len(kept) == 1
        live = [e["progress"]["done"] for e in events.of("job.progress")]
        assert len(live) >= 3 and live == sorted(set(live)) and max(live) <= 30, live
        assert {e["job_id"] for e in events.of("job.progress")} == {job.job_id}
        request_cancel(catalog, job.job_id)
        assert stop.wait(5)
        job.finish("cancelled", exit_code=130)


def test_fr_ui_05_a_run_in_a_terminal_is_seen_too(
    interface: Interface, storage: Path, tmp_path: Path, base_url: str
) -> None:
    path = tmp_path / "report.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: report\ntitle: Annual report\ndescription: A.\n'
        f"target:\n  url: {base_url}/file.bin\n  type: file\n  scope: file\n"
        "strategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    with listening(interface) as events:
        result = runner.invoke(app, ["run", str(path), "--storage", str(storage), "--json"])
        assert result.exit_code == 0, result.output
        job_id = json.loads(result.stdout)["job_id"]
        events.wait("capture.finished", job_id=job_id)
    (item,) = ask(interface, "GET", "/projects")[1]["projects"]
    assert item["title"] == "Annual report" and item["captures"] == 1 and item["bytes"] > 0


def test_a_page_that_does_not_read_is_let_go(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events_module, "MAX_STREAMS", 2)
    with listening(interface) as first, listening(interface):
        assert ask(interface, "GET", "/events")[0] == 503
        stream = interface.hub._streams[-1]
        for number in range(events_module.WAITING_EVENTS + 100):
            stream.put("job.log", {"n": number})
        interface.hub.emit("project.updated", {"project_id": "prj_a"})
        first.wait("project.updated", project_id="prj_a")
    interface.hub.close()
    assert interface.hub.open() is None


def test_nfr_rel_05_the_server_outlives_its_queue(
    interface: Interface, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve_module, "RESTART", 0.5)
    worker = interface.worker
    collect = worker._collect
    broken = [True]

    def fail(catalog: Catalog) -> None:
        if broken[0]:
            raise RuntimeError("nobody expected this")
        collect(catalog)

    with listening(interface) as events:
        monkeypatch.setattr(worker, "_collect", fail)
        events.wait("storage.warning", kind="worker")
        wait_for(lambda: not ask(interface, "GET", "/status")[1]["worker_running"], "a stop")
        broken[0] = False
        assert save(interface, f"{base_url}/file.bin")["state"] == "completed"
        assert ask(interface, "GET", "/status")[1]["worker_running"]


@pytest.mark.skipif(sys.platform == "win32", reason="looks at a process by its id")
def test_a_queue_that_fails_while_it_stops_does_not_keep_the_server(
    storage: Path, tmp_path: Path, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(catalog: Catalog) -> None:
        raise RuntimeError("nobody expected this")

    with Interface(storage, verify_every=0) as interface:
        queue_slow(storage, tmp_path, base_url)
        (run,) = wait_for(lambda: list(interface.worker.runs.values()), "the run")
        monkeypatch.setattr(interface.worker, "_collect", fail)
        began = time.monotonic()
    assert time.monotonic() - began < 15
    assert run.process.wait(5) != 0


# --- the library --------------------------------------------------------------------------


def test_the_library_is_searched_and_paged(storage: Path) -> None:
    titles = ["Музей маяков", "Письма смотрителя", "Harbour museum"]
    for number, title in enumerate(titles):
        folder = storage / f"collections/{'sea' if number else 'coast'}/projects/p{number}"
        folder.mkdir(parents=True)
        (folder / "project.yaml").write_text(
            f'maruvan: "1.0"\nkind: project\nid: prj_0000000000000000000000000{number}\n'
            f"name: p{number}\ntitle: {title}\ndescription: A.\n"
            f"target:\n  url: https://example.org/{number}\n  type: website\n",
            encoding="utf-8",
        )
    # projects that came without a command are listed after the start
    with Interface(storage, verify_every=0) as interface:

        def titled(query: str) -> list[str]:
            status, document = ask(interface, "GET", f"/projects?{query}")
            assert status == 200, document
            return [item["title"] for item in document["projects"]]

        wait_for(lambda: len(titled("")) == 3, "the projects")
        assert sorted(titled("")) == sorted(titles)
        assert titled(urlencode({"q": "МУЗЕЙ"})) == ["Музей маяков"]
        assert titled(urlencode({"q": "museum harbour"})) == ["Harbour museum"]
        assert titled(urlencode({"q": "example.org/1"})) == ["Письма смотрителя"]
        assert titled("q=submarine") == []
        assert titled("collection=coast") == ["Музей маяков"]
        assert ask(interface, "GET", "/collections")[1]["collections"] == [
            {"name": "coast", "projects": 1}, {"name": "sea", "projects": 2},
        ]  # fmt: skip
        seen: list[str] = []
        cursor = ""
        while cursor is not None:
            page = f"limit=1{'&' if cursor else ''}{cursor}"
            _, document = ask(interface, "GET", f"/projects?{page}")
            seen += [item["title"] for item in document["projects"]]
            following = document["next_cursor"]
            cursor = urlencode({"cursor": following}) if following else None  # type: ignore[assignment]
        assert sorted(seen) == sorted(titles) and len(seen) == 3


@unplugs
def test_fr_sto_14_the_storage_goes_away_and_comes_back(
    interface: Interface, storage: Path, base_url: str
) -> None:
    save(interface, f"{base_url}/file.bin")
    away = storage.with_name("away")
    with listening(interface) as events:
        storage.rename(away)
        events.wait("storage.warning", kind="away")
        status, document = ask(interface, "GET", "/projects")
        assert (status, document["error"]["code"]) == (503, "storage")
        status, document = ask(interface, "GET", "/status")
        assert status == 200 and not document["storage"]["available"]
        assert not storage.exists()  # nothing is made in its place
        away.rename(storage)
        events.wait("storage.warning", kind="back")
    assert len(ask(interface, "GET", "/projects")[1]["projects"]) == 1


def test_status(interface: Interface, storage: Path, base_url: str) -> None:
    job = save(interface, f"{base_url}/file.bin")
    status, document = ask(interface, "GET", "/status")
    assert status == 200 and document["storage"]["path"] == str(storage)
    assert document["storage"]["available"] and document["storage"]["free"] > 0
    assert document["replay"] and document["workers"] == 2 and document["damaged"] == []
    folder = Path(ask(interface, "GET", f"/captures/{job['capture_id']}")[1]["folder"])
    (saved,) = (folder / "data" / "files").iterdir()
    saved.chmod(0o644)
    saved.write_bytes(b"changed")
    checked = runner.invoke(app, ["verify", str(folder), "--storage", str(storage)])
    assert checked.exit_code == ExitCode.INVALID
    assert ask(interface, "GET", "/status")[1]["damaged"] == [job["capture_id"]]
    capture = ask(interface, "GET", f"/captures/{job['capture_id']}")[1]
    assert not capture["integrity"]["valid"] and capture["integrity"]["first_problems"]
    strategies = ask(interface, "GET", "/strategies")[1]["strategies"]
    site = next(s for s in strategies if s["id"] == "web.site.http")
    assert site["available"] and "max_pages" in site["options_schema"]["properties"]
    assert set(site["pros"]) == {"ru", "en"}
    # the page shows the title in its language; describe itself keeps the two of the strategy
    for name in ("title", "description"):
        assert set(site[name]) == set(LANGUAGES) and len(set(site[name].values())) == 5


# --- captures opened from the interface (FR-VIEW-01, FR-VIEW-03) --------------------------


def test_nfr_sec_02_a_capture_opens_in_an_origin_of_its_own(
    interface: Interface, base_url: str, website: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = save(interface, website, name="site")["capture_id"]
    file = save(interface, f"{base_url}/file.bin", name="file")["capture_id"]
    views = {}
    for capture, mode in ((site, "replay"), (file, "static")):
        asked = {"language": "ru", "mode": mode}
        status, view = ask(interface, "POST", f"/captures/{capture}/view", asked)
        assert status == 200 and view["mode"] == mode and view["url"].startswith("/view/")
        assert ask(interface, "POST", f"/captures/{capture}/view", asked)[1] == view
        response, body = send(interface, "GET", view["url"])
        assert response.status == 200 and b'lang="ru"' in body
        views[capture] = (view, response.headers["Content-Security-Policy"])
        assert send(interface, "GET", f"{view['url']}shell.css")[0].status == 200
        assert send(interface, "GET", f"{view['url']}none")[0].status == 404
    assert views[site][0]["can_replay"] and views[file][0]["can_replay"] is False
    replays = {key: item.viewer.replay for key, item in interface.views._open.items()}
    origins = {replay.origin for replay in replays.values()} | {interface.server.origin}
    assert len(origins) == 3
    for (capture, _, _), replay in replays.items():
        policy = views[capture][1]
        # the page shows its own capture only, and only the interface shows the page
        assert f"frame-src {replay.origin};" in policy and "frame-ancestors 'self'" in policy
        assert replay.policy.endswith(interface.server.origin)
        assert (
            interface.server.token
            not in send(interface, "GET", views[capture][0]["url"])[1].decode()
        )
        headers = {
            "Authorization": f"Bearer {interface.server.token}", "Origin": replay.origin
        }  # fmt: skip
        assert send(interface, "GET", "/api/v1/status", headers=headers)[0].status == 403
    assert send(interface, "GET", "/view/wrong/")[0].status == 404
    status, document = ask(interface, "POST", f"/captures/{file}/view", {"mode": "replay"})
    assert (status, document["error"]["code"]) == (400, "usage")
    # the text of the pages without ReplayWeb.page
    monkeypatch.setattr(viewer_module, "replay_assets", lambda: None)
    monkeypatch.setattr(views_module, "replay_assets", lambda: None)
    status, view = ask(interface, "POST", f"/captures/{site}/view", {"language": "en"})
    assert view["mode"] == "static" and view["replay_missing"] and view["can_replay"]
    status, document = ask(
        interface, "POST", f"/captures/{site}/view", {"mode": "replay", "language": "en"}
    )
    assert (status, document["error"]["code"]) == (422, "access")
    assert "maruvan[view]" in document["error"]["message"]


def test_the_oldest_view_is_closed(
    interface: Interface, base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(views_module, "KEPT", 1)
    capture = save(interface, f"{base_url}/file.bin")["capture_id"]
    plain = {"language": "en", "mode": "static"}
    _, first = ask(interface, "POST", f"/captures/{capture}/view", plain)
    replay = next(iter(interface.views._open.values())).viewer.replay
    _, second = ask(interface, "POST", f"/captures/{capture}/view", {**plain, "language": "ru"})
    assert send(interface, "GET", first["url"])[0].status == 404
    assert send(interface, "GET", second["url"])[0].status == 200
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", replay.server_port), 1).close()


PAGE = """<!DOCTYPE html><title>interface</title><p id="state"></p><p id="events"></p>
<iframe id="view"></iframe><script src="app.js"></script>"""
SCRIPT = """(async () => {
  const code = new URLSearchParams(location.hash.slice(1)).get("code");
  history.replaceState(null, "", "/");
  const session = await fetch("/api/v1/session", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code }),
  });
  const { token } = await session.json();
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const listed = await (await fetch("/api/v1/projects", { headers })).json();
  document.getElementById("state").textContent = listed.projects[0].title;
  const capture = listed.projects[0].latest.capture_id;
  const answer = await fetch(`/api/v1/captures/${capture}/view`, {
    method: "POST", headers, body: "{}" });
  document.getElementById("view").src = (await answer.json()).url;
  const events = await fetch("/api/v1/events", { headers });
  const reader = events.body.pipeThrough(new TextDecoderStream()).getReader();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    document.getElementById("events").textContent += value;
  }
})();"""
REACH = """async ([origin, view, token]) => {
  // what a saved page could try, had it found every secret
  const result = {};
  const attempt = async (name, action) => {
    try { result[name] = String(await action()); } catch (e) { result[name] = "refused"; }
  };
  const headers = { Authorization: `Bearer ${token}` };
  await attempt("api", async () => (await fetch(`${origin}/api/v1/status`, { headers })).status);
  await attempt("page", async () => (await fetch(origin + view)).status);
  await attempt("capture", () => window.parent.parent.document.title);
  await attempt("top", () => window.top.document.title);
  return result;
}"""


@needs_browser
def test_ac_21_a_page_shows_a_capture_that_cannot_reach_it(
    storage: Path, tmp_path: Path, website: str
) -> None:
    """The policies allow what the interface needs: the code of the address, requests, live
    events and the capture in a frame of a frame. The saved page gets nothing of it."""
    from playwright.sync_api import expect, sync_playwright

    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.html").write_text(PAGE, encoding="utf-8")
    (pages / "app.js").write_text(SCRIPT, encoding="utf-8")
    with Interface(storage, pages=pages, verify_every=0) as interface:
        save(interface, website, title="The lighthouse")
        with sync_playwright() as playwright:
            browser = open_browser(playwright)
            page = browser.new_page()
            page.goto(interface.server.browser_url())
            expect(page.locator("#state")).to_have_text("The lighthouse")
            expect(page.locator("#events")).to_contain_text("event: ready")
            assert "code" not in page.url
            interface.hub.emit("project.updated", {"project_id": "prj_live"})
            expect(page.locator("#events")).to_contain_text("prj_live")

            def saved() -> Any:
                page.wait_for_timeout(50)
                return next(
                    (f for f in page.frames if "/replay/w/" in f.url and f.title() == "Lighthouse"),
                    None,
                )

            frame = wait_for(saved, "the saved page")
            view = urlsplit(page.locator("#view").get_attribute("src") or "").path
            result = frame.evaluate(REACH, [interface.server.origin, view, interface.server.token])
            # its parent is the player, which shares its origin (ADR-0038); the page around the
            # player and the interface do not
            assert result["capture"] == result["top"] == "refused"
            for name in ("api", "page"):
                # wabac.js answers for an address that was not saved
                assert result[name] in ("refused", "404"), result
            browser.close()


# --- the command --------------------------------------------------------------------------


def start(storage: Path, *options: str) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    process = subprocess.Popen(
        [sys.executable, "-m", "maruvan_cli", "serve", "--no-open", "--json", "--verify-every",
         "0", "--storage", str(storage), *options],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )  # fmt: skip
    assert process.stdout is not None
    line = process.stdout.readline()
    if not line:
        raise AssertionError(process.communicate()[1])
    return process, json.loads(line)


@pytest.mark.skipif(sys.platform == "win32", reason="sends signals to the server")
@pytest.mark.parametrize("signum", [signal.SIGTERM, getattr(signal, "SIGHUP", None)])
def test_nfr_perf_01_serve_starts_fast_and_its_jobs_survive_a_stop(
    signum: int, storage: Path, tmp_path: Path, base_url: str
) -> None:
    job_id = queue_slow(storage, tmp_path, base_url)

    def running() -> bool:
        with Catalog.open(storage) as catalog:
            events = get_job(catalog, job_id, events=100)["events"]
        return any("run started" in str(event.get("message")) for event in events)

    began = time.monotonic()
    process, document = start(storage)
    try:
        assert time.monotonic() - began < 6  # NFR-PERF-01 wants 3 s; tests run side by side
        parts = urlsplit(document["url"])
        assert parts.hostname == "127.0.0.1" and parts.fragment.startswith("token=")
        assert document["opened"] is False and document["storage"] == str(storage)
        wait_for(running, "the run")
        process.send_signal(signum)
        assert process.wait(60) == 0
    finally:
        process.kill()
        process.communicate()
    with Catalog.open(storage) as catalog:
        (job,) = list_jobs(catalog)
    assert job["state"] == "queued" and job["attempts"] == 0
    # NFR-MAINT-07: the log tells what the server did, and has no key to it
    log = Path(document["log"]).read_text(encoding="utf-8")
    lines = [json.loads(line) for line in log.splitlines()]
    assert [line["message"] for line in lines] == [
        "the interface started", "a job started", "a job ended", "the interface stopped",
    ]  # fmt: skip
    assert lines[0]["data"]["storage"] == str(storage)
    assert lines[1]["data"]["job_id"] == job_id and lines[2]["data"]["state"] == "queued"
    assert parts.fragment.removeprefix("token=") not in log


def test_nfr_maint_07_an_unexpected_error_is_in_the_log(
    interface: Interface, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the shelf broke")

    monkeypatch.setattr("maruvan_cli.serve.api.list_collections", broken)
    with logging_to_file() as path:
        status, document = ask(interface, "GET", "/collections")
    assert status == 500 and path is not None
    message = document["error"]["message"]
    assert "RuntimeError" in message and str(path) in message and "shelf" not in message
    assert "the shelf broke" in path.read_text(encoding="utf-8")


def fill(storage: Path, count: int) -> None:
    """A library of many projects, with three captures and two jobs each; the first job has a
    long journal. Only the catalog has them, which is all that the lists read."""
    rows: dict[Any, list[dict[str, Any]]] = {projects: [], captures: [], jobs: [], job_events: []}
    for n in range(count):
        name, moment = (
            f"site-{n:05}",
            dt.datetime(2026, 1, 1, tzinfo=dt.UTC) + dt.timedelta(hours=n),
        )
        folder = f"collections/default/projects/{name}"
        rows[projects].append(
            {
                "id": f"prj_{name}",
                "collection_id": "default",
                "name": name,
                "title": f"Сайт {n}",
                "input_url": f"https://{name}.example/",
                "resource_type": "website",
                "strategy_id": "web.site.http",
                "file_path": f"{folder}/project.yaml",
                "last_capture_at": moment,
                "updated_at": moment,
            }
        )
        rows[captures] += [
            {
                "id": f"cap_{name}-{k}",
                "project_id": f"prj_{name}",
                "status": "complete",
                "started_at": moment,
                "finished_at": moment,
                "bytes": 1000,
                "package_path": f"{folder}/captures/{k}",
            }
            for k in range(3)
        ]
        rows[jobs] += [
            {
                "id": f"job_{name}-{k}",
                "kind": "capture",
                "project_id": f"prj_{name}",
                "project_name": name,
                "state": "succeeded" if n % 50 else "paused",
                "created_at": moment,
            }
            for k in range(2)
        ]
    rows[job_events] = [
        {
            "job_id": "job_site-00000-0",
            "ts": dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            "level": "info",
            "type": "log",
            "payload_json": {"message": f"line {k}"},
        }
        for k in range(10_000)
    ]
    with Catalog.open(storage) as catalog, catalog.write() as conn:
        for table, values in rows.items():
            conn.execute(insert(table), values)


def test_nfr_perf_01_actions_are_answered_fast(
    interface: Interface, storage: Path, website: str
) -> None:
    job = save(interface, website)
    fill(storage, 2000)
    ids = {"project_id": job["project_id"], "capture_id": job["capture_id"]}
    # a detection waits for the resource, not for the server; what a site does not have is in
    # test_serve_feed.py, test_serve_files.py and the others, a package in
    # test_serve_package.py, two captures in test_serve_diff.py, and an object in
    # test_serve_versions.py
    paths = [
        route.path.format(**ids, job_id="job_site-00000-0")
        for route in ROUTES
        if route.method == "GET"
        and not route.path.startswith(("/detect", "/batches", "/events", "/search", "/imports"))
        and "/feed" not in route.path
        and "/files" not in route.path
        and "/posts" not in route.path
        and "/videos" not in route.path
        and "/package" not in route.path
        and "/diff/" not in route.path
        and not route.path.endswith("/history")
    ]
    cursor = ask(interface, "GET", "/projects")[1]["next_cursor"]
    actions: list[tuple[str, str, Any]] = [
        *(("GET", path, None) for path in paths),
        ("GET", f"/projects?{urlencode({'cursor': cursor})}", None),
        ("GET", f"/projects?{urlencode({'q': 'сайт 1'})}", None),
        ("GET", "/projects?q=nothing-has-this", None),
        ("GET", "/jobs?group=attention", None),
        ("GET", "/search?q=lighthouse", None),
        ("POST", f"/captures/{ids['capture_id']}/view", {}),
    ]
    times: dict[str, list[float]] = {}
    for _ in range(10):
        for method, path, body in actions:
            began = time.monotonic()
            status, document = ask(interface, method, path, body)
            times.setdefault(path, []).append(time.monotonic() - began)
            assert status < 300, (path, document)
    everything = [seconds for each in times.values() for seconds in each]
    slowest = {path: round(max(each), 3) for path, each in times.items()}
    assert statistics.quantiles(everything, n=20)[-1] <= 0.2, slowest  # p95


def test_serve_refuses_a_taken_port_and_a_foreign_folder(storage: Path, tmp_path: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = str(taken.getsockname()[1])
        result = runner.invoke(
            app, ["serve", "--no-open", "--port", port, "--storage", str(storage), "--json"]
        )
    assert result.exit_code == ExitCode.CONFLICT and "is taken" in result.output
    folder = tmp_path / "documents"
    folder.mkdir()
    (folder / "letter.txt").write_text("a letter", encoding="utf-8")
    result = runner.invoke(app, ["serve", "--no-open", "--storage", str(folder), "--json"])
    assert result.exit_code == ExitCode.CONFLICT and "is not a Maruvan storage" in result.output
    assert [p.name for p in folder.iterdir()] == ["letter.txt"]
