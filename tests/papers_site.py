"""A site that publishes documents, the way real ones do it: under good names and bad ones,
twice, compressed, and beside texts that nobody would call a document (FR-SRCH-02, ADR-0047)."""

from __future__ import annotations

import gzip
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

from documents_fixture import MIMES, docx, odt, pdf
from maruvan_core.runner import RunRequest, RunResult, run_project

CHANGED = "Tue, 07 May 2024 09:00:00 GMT"
CHARTER = pdf("The charter", "Of the keepers", "The dues of a keeper")
LEASE = docx("The lease of the boathouse")


@dataclass
class Answer:
    body: bytes
    mime: str | None
    headers: dict[str, str] = field(default_factory=dict)
    status: int = 200


ANSWERS: dict[str, Answer] = {
    "/keeper": Answer(b"<title>Keeper</title><p>The keeper and his boat.</p>", "text/html"),
    "/charter.pdf": Answer(CHARTER, MIMES["pdf"], {"Last-Modified": CHANGED}),
    # the same content at another address: a revisit record
    "/old/charter-2.pdf": Answer(CHARTER, MIMES["pdf"]),
    # the name is only in a header, and the type says nothing
    "/get?id=2": Answer(
        LEASE,
        "application/octet-stream",
        {"Content-Disposition": f"attachment; filename*=UTF-8''{quote('Договор.docx')}"},
    ),
    "/raw?id=3": Answer(
        b"Rules of the harbour\n",
        "text/plain",
        {"Content-Disposition": 'attachment; filename="Правила.txt"'},
    ),
    # the encoding of an old site
    "/raw?id=4": Answer(
        docx("The dowry of the mermaid"),
        "application/octet-stream",
        {"Content-Disposition": "attachment; filename=Опись.docx"},
    ),
    # neither the address nor a header says what it is
    "/download.php?id=1": Answer(pdf("A list of schooners"), MIMES["pdf"]),
    # compressed on the way, as servers do with texts
    "/rules.odt": Answer(
        gzip.compress(odt("The anchorage is free")), MIMES["odt"], {"Content-Encoding": "gzip"}
    ),
    "/README": Answer(b"Where the foghorn is kept\n", "text/plain"),
    "/table.csv": Answer(b"part;year\nlamp;1901\n", "text/csv"),
    # one address in WARC, where a secret is masked, and two documents
    "/paper.txt?token=1": Answer(b"The first secret paper\n", "text/plain"),
    "/paper.txt?token=2": Answer(b"The second secret paper\n", "text/plain"),
    # no documents
    "/app.js": Answer(b"let foghorn = 1", "text/plain"),
    "/list.json": Answer(b'{"foghorn": 1}', "text/plain"),
    "/server.log": Answer(b"foghorn started\n", "text/plain"),
    "/lost.pdf": Answer(b"<title>Lost</title><p>We moved the foghorn</p>", "text/html"),
    "/missing.pdf": Answer(b"no foghorn", MIMES["pdf"], status=404),
    "/empty.txt": Answer(b"", "text/plain"),
    "/long.txt": Answer(b"foghorn " * 40_000, "text/plain"),
    "/robots.txt": Answer(b"User-agent: *\nDisallow: /foghorn/\n", "text/plain"),
}
DOCUMENTS = {
    "/charter.pdf": "charter.pdf",
    "/old/charter-2.pdf": "charter-2.pdf",
    "/get?id=2": "Договор.docx",
    "/raw?id=3": "Правила.txt",
    "/raw?id=4": "Опись.docx",
    "/download.php?id=1": "download.php.pdf",
    "/rules.odt": "rules.odt",
    "/README": "README",
    "/table.csv": "table.csv",
}
"""The documents and their names, without the two papers."""
LIMIT = 200_000
"""``max_file_bytes``: ``/long.txt`` is cut there."""


class _Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        answers: dict[str, Answer] = self.server.answers  # type: ignore[attr-defined]
        found = answers.get(self.path)
        if self.path == "/":
            links = "".join(f"<a href='{path}'>x</a>" for path in answers if path != "/robots.txt")
            found = Answer(f"<title>Papers</title>{links}".encode(), "text/html")
        found = found or Answer(b"nothing", "text/html", status=404)
        self.send_response(found.status)
        if found.mime:
            self.send_header("Content-Type", found.mime)
        for name, value in found.headers.items():
            # bytes as they are: many servers put letters into a header
            encoding = "cp1251" if "Опись" in value else "utf-8"
            self._headers_buffer.append(  # type: ignore[attr-defined]
                f"{name}: {value}\r\n".encode(encoding)
            )
        self.send_header("Content-Length", str(len(found.body)))
        self.end_headers()
        self.wfile.write(found.body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@contextmanager
def serve_papers(answers: dict[str, Answer] | None = None) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.answers = ANSWERS if answers is None else answers  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def crawl(folder: Path, url: str, start: str = "/", **options: Any) -> RunResult:
    """Save the site into ``<folder>/storage``, from the address ``start`` on."""
    path = folder / "papers.yaml"
    given = {"max_file_bytes": LIMIT, "concurrency": 1, **options}
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: papers\ntitle: Papers\ndescription: Test.\n'
        f"target:\n  url: {url}{start}\nnetwork:\n  per_host_rps: 1000\n"
        "strategy:\n  id: web.site.http\n  options:\n"
        + "".join(f"    {name}: {str(value).lower()}\n" for name, value in given.items()),
        encoding="utf-8",
    )
    return run_project(RunRequest(path=path, storage_root=folder / "storage", http_backoff=0))


def save_papers(folder: Path, **options: Any) -> Path:
    """A finished capture of the site."""
    with serve_papers() as url:
        result = crawl(folder, url, **options)
    assert result.exit_code == 0, result.message
    assert result.capture_dir is not None
    return result.capture_dir
