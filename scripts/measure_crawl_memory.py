"""Measure the memory of `web.site.http` on a site of a million URLs (NFR-PERF-06).

Each case is a capture in a process of its own, against a site this script serves on
127.0.0.1; they run side by side and take about two minutes and 6 GB of temporary space:

- `pages`: the crawl has saved a million pages and finishes the capture (index, list of
  pages, logs, entities, package);
- `queue`: an interrupted crawl with a million URLs in its queue goes on for 20 seconds;
- `seeds`: a new crawl whose `seeds_file` has a million start URLs.

    uv run python scripts/measure_crawl_memory.py

It prints the peak of the resident memory of each case and exits with 1 when one is above
the limit of 500 MB. `--urls 100000` makes a quick run. macOS and Linux only.
tests/test_crawl_memory.py checks the same with a few thousand URLs.
"""

from __future__ import annotations

import argparse
import os
import resource
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CASES = ("pages", "queue", "seeds")
LIMIT_MB = 500
TEXT = "The text of a page of the archive, which goes into its entity. " * 32  # 2 KB
WHEN = "2026-01-01T00:00:00Z"


class Site(BaseHTTPRequestHandler):
    """Pages `?v=N` with links to eight more, without robots.txt and sitemaps."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        _, _, number = self.path.partition("?v=")
        if self.path != "/" and not number.isdigit():
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        n = int(number or 0)
        links = "".join(f"<a href='/p/{8 * n + i}?v={8 * n + i}'>x</a>" for i in range(1, 9))
        # letters: pages that differ in digits only count as duplicates
        name = str(n).translate(str.maketrans("0123456789", "abcdefghij"))
        body = f"<html><title>{name}</title><p>{name} {TEXT}</p>{links}</html>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def urls(site: str, count: int) -> Iterator[str]:
    """Addresses with a path of their own and a query: the trap guard counts each path."""
    return (f"{site}/section-{n // 1000}/page-{n}/?v={n}" for n in range(count))


def fill(frontier: Any, case: str, site: str, count: int) -> None:
    """The state of a crawl that has saved, or has queued, `count` pages."""
    from maruvan_core.web import index_entry

    frontier.begin()
    for n, url in enumerate(urls(site, count)):
        if n and n % 10_000 == 0:  # one transaction would take the space twice more
            frontier.commit()
            frontier.begin()
        frontier.add(url, "page", 1, f"{site}/")
        if case == "queue":
            continue
        frontier.done(url)
        frontier.add_result(
            url, "page", 200, 3000, "response", WHEN, "text/html", "127.0.0.1", None
        )
        frontier.add_cdx(
            index_entry(
                url=url,
                warc_date=WHEN,
                mime="text/html",
                status=200,
                digest=f"sha1:{n:032d}",
                length="1200",
                offset=str(n * 1200),
                filename="earlier.warc.gz",
            )
        )
        frontier.add_page({"id": f"{n:032x}", "url": url, "ts": WHEN, "title": f"Page {n}"})
        frontier.add_entity(
            {
                "id": f"ent_{n:026d}",
                "project_id": "prj",
                "kind": "page",
                "platform": None,
                "native_id": url,
                "url": url,
                "title": f"Page {n}",
                "text": TEXT,
                "lang": "en",
                "extra": {"status": 200, "mime": "text/html"},
            }
        )
    frontier.commit()
    frontier.close()


def capture(case: str, site: str, count: int, root: Path) -> None:
    """Run the capture of one case in this process and print what it took."""
    os.environ["MARUVAN_CONFIG"] = str(root / "settings.yaml")
    os.environ["MARUVAN_CREDENTIALS_DIR"] = str(root / "credentials")
    os.environ["MARUVAN_PACING_FILE"] = str(root / "pacing.sqlite")
    os.environ["MARUVAN_MIN_FREE_SPACE"] = "0"  # no pause: the folder is deleted at the end
    from maruvan_core.runner import RunRequest, run_project
    from maruvan_strategies import web_site_http

    frontier = web_site_http.Frontier

    class Filled(frontier):  # type: ignore[misc, valid-type]
        def __init__(self, path: Path) -> None:
            if case != "seeds" and not path.exists():
                fill(frontier(path), case, site, count)
            super().__init__(path)

    web_site_http.Frontier = Filled  # type: ignore[misc]
    options = ""
    if case == "seeds":
        with (root / "seeds.txt").open("w", encoding="utf-8") as fh:
            fh.writelines(f"{url}\n" for url in urls(site, count))
        options = "    seeds_file: seeds.txt\n"
    project = root / "project.yaml"
    project.write_text(
        'maruvan: "1.0"\nkind: project\nname: memory\ntitle: Memory\n'
        f"description: A site of {count} URLs.\ntarget:\n  url: {site}/\n"
        "network:\n  per_host_rps: 100000\n  per_host_connections: 8\n"
        "strategy:\n  id: web.site.http\n  options:\n"
        f"    max_pages: {count * 10}\n    max_bytes: 1TB\n    max_duration: 20s\n"
        f"    concurrency: 8\n{options}",
        encoding="utf-8",
    )
    started = time.monotonic()
    result = run_project(RunRequest(path=project, storage_root=root / "storage"))
    if result.manifest is None:
        raise SystemExit(f"{case}: no capture: {result.message}")
    unit = 1 << 20 if sys.platform == "darwin" else 1 << 10  # bytes on macOS, KB on Linux
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // unit
    pages = result.manifest["stats"]["pages"]
    left = f"; {result.message.split(';')[0]}" if result.message else ""
    verdict = "ok" if peak <= LIMIT_MB else f"above {LIMIT_MB} MB"
    print(
        f"{case}: peak {peak} MB, {verdict} ({count} URLs, {pages} pages saved, "
        f"{time.monotonic() - started:.0f} s{left})",
        flush=True,
    )
    raise SystemExit(0 if peak <= LIMIT_MB else 1)


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the memory of large crawls.")
    parser.add_argument("--urls", type=int, default=1_000_000)
    parser.add_argument("--case", choices=CASES, action="append", help="default: all")
    parser.add_argument("--site", help=argparse.SUPPRESS)  # set for the process of a case
    parser.add_argument("--root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    cases = args.case or list(CASES)
    if args.site:
        capture(cases[0], args.site, args.urls, args.root)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory(prefix="maruvan-memory-") as folder:
        running = []
        for case in cases:
            root = Path(folder, case)
            root.mkdir()
            command = [sys.executable, __file__, "--case", case, "--urls", str(args.urls)]
            command += ["--site", site, "--root", str(root)]
            running.append(subprocess.Popen(command))
        failed = [process.wait() != 0 for process in running]
    return 1 if any(failed) else 0


if __name__ == "__main__":
    sys.exit(main())
