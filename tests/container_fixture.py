"""A fake Docker with a fake Browsertrix Crawler for the tests (FR-TOOL-06, ADR-0068).

The program answers the questions of Maruvan as the client of Docker does, and its ``run`` leaves
in the mounted folder what the real crawler 1.15.6 leaves there: WARC files, lists of pages and
of skipped addresses, and the saved state of its queue. What the site has is in ``site.json``; the
scope, the limits and the exclusions are those that Maruvan wrote into the settings.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ENGINE = r"""
import csv, json, os, re, signal, sys, time
from pathlib import Path

HOME = Path(__HOME__)
args = sys.argv[1:]
with open(HOME / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
about = json.loads((HOME / "engine.json").read_text(encoding="utf-8"))
images = HOME / "images.json"


def known():
    return json.loads(images.read_text(encoding="utf-8")) if images.is_file() else []


def fail(text, code=1):
    print(text, file=sys.stderr)
    sys.exit(code)


if args[0] == "version":
    if about.get("silent"):
        print(json.dumps({"Client": about["version"].get("Client"), "Server": None}))
        fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.")
    print(json.dumps(about["version"]))
    sys.exit(0)
if args[:2] == ["image", "inspect"]:
    if args[-1] not in known():
        fail(f"Error response from daemon: No such image: {args[-1]}")
    print("3000000000" if "{{.Size}}" in args else "sha256:1234")
    sys.exit(0)
if args[:2] == ["image", "rm"]:
    images.write_text(json.dumps([name for name in known() if name != args[2]]))
    sys.exit(0)
if args[0] == "pull":
    if about.get("offline"):
        fail("Error response from daemon: Get \"https://registry-1.docker.io/v2/\": EOF")
    images.write_text(json.dumps([*known(), args[-1]]))
    sys.exit(0)
if args[0] == "kill":
    (HOME / "signals").open("a").write(args[2] + "\n")
    sys.exit(0)
if args[0] == "rm":
    (HOME / "removed").open("a").write(args[-1] + "\n")
    sys.exit(0)
if args[0] != "run":
    fail(f"unexpected arguments {args}", 2)

# --- the crawler -----------------------------------------------------------------------------

from io import BytesIO

from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

plan = json.loads((HOME / "site.json").read_text(encoding="utf-8"))
if plan.get("engine_error"):
    fail(plan["engine_error"], 125)
if not args[args.index("--pageExtraDelay") + 1].isdigit():
    fail("ERR value is not an integer or out of range")
# the real one prints the rules of the crawl, which look like addresses and are none
print('{"logLevel":"info","context":"general","message":"Seeds","details":'
      '[{"include":["/^https?://(?:site)[/?#]/"]}]}', flush=True)
if "--mount" in args:
    fields = next(csv.reader([args[args.index("--mount") + 1]]))
    folder = Path(next(one[7:] for one in fields if one.startswith("source=")))
else:
    folder = Path(args[args.index("--volume") + 1].rpartition(":/crawls")[0])
program = args[args.index("crawl") + 1 :]
config = json_or_state = (folder / program[program.index("--config") + 1][len("/crawls/"):])
text = config.read_text(encoding="utf-8")
head, _, saved = text.partition("\nstate: ")
settings = json.loads(head)
done = json.loads(saved) if saved else []
site = folder / "collections" / settings["collection"]
for name in ("archive", "pages", "reports", "crawls", "logs"):
    (site / name).mkdir(parents=True, exist_ok=True)
log_file = site / "logs" / f"2027010210000{len(list((site / 'logs').iterdir()))}000.log"


def say(level, context, message, /, **details):
    line = json.dumps({"timestamp": "2027-01-02T10:00:00.000Z", "logLevel": level,
                       "context": context, "message": message, "details": details})
    print(line, flush=True)
    with log_file.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def save_state():
    number = len(list((site / "crawls").iterdir()))
    state = head + "\nstate: " + json.dumps(done) + "\n"
    (site / "crawls" / f"2027010210000{number}-maruvan.yaml").write_text(state, encoding="utf-8")


def add(name, row):
    path = site / name
    if not path.exists() and "pages/" in name:
        path.write_text(json.dumps({"format": "json-pages-1.0", "id": "pages"}) + "\n")
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(row) + "\n")


def skip(url, reason, depth=1):
    add("reports/skippedPages.jsonl", {"url": url, "seedUrl": "", "depth": depth,
        "seed": depth == 0, "reason": reason, "ts": "2027-01-02T10:00:00.000Z"})


run = len(list((site / "archive").iterdir()))
main = (site / "archive" / f"browsertrix-maruvan-rec-{run}-20270102100000000-0.warc.gz").open("wb")
texts = (site / "archive" / f"browsertrix-maruvan-text-20270102100000{run:03}.warc.gz").open("wb")
records, text_records = WARCWriter(main, gzip=True), WARCWriter(texts, gzip=True)
info = {"software": "Browsertrix-Crawler 1.15.6", "format": "WARC File Format 1.1"}
records.write_record(records.create_warcinfo_record(main.name, info))


def record(one):
    body = one.get("body", "").encode()
    status = one.get("status", 200)
    fields = [("Content-Type", one.get("mime", "text/html")), ("Content-Length", str(len(body))),
              *one.get("headers", {}).items()]
    http = StatusAndHeaders(f"{status} OK", fields, protocol="HTTP/1.1")
    found = records.create_warc_record(one["url"], "response", payload=BytesIO(body),
        http_headers=http, warc_headers_dict={"WARC-Date": one.get("date", "2027-01-02T10:00:00Z")})
    asked = StatusAndHeaders("GET / HTTP/1.1", [("Sec-Fetch-Dest", one.get("dest", "document"))],
        is_http_request=True)
    records.write_request_response_pair(
        records.create_warc_record(one["url"], "request", http_headers=asked), found)


seeds = [one if isinstance(one, str) else one["url"] for one in settings["seeds"]]
inside = [re.compile(pattern) for pattern in settings.get("include", [])]
outside = [re.compile(pattern) for pattern in settings["exclude"]]
opened = len(done)
code = plan.get("exit", 0)
hit = False
for one in plan["pages"]:
    url = one["url"]
    if url in done:
        continue
    if url not in seeds:
        if settings["scopeType"] == "page" or not any(rule.search(url) for rule in inside):
            skip(url, "outOfScope")
            continue
        if any(rule.search(url) for rule in outside):
            skip(url, "outOfScopeUserExclusion")
            continue
        if settings["useRobots"] and one.get("robots"):
            skip(url, "robotsTxt")
            continue
    if opened >= settings["pageLimit"]:
        skip(url, "pageLimit")
        hit = True
        continue
    if plan.get("stop_after") == opened and not saved:
        break
    opened += 1
    depth = 0 if url in seeds else 1
    say("info", "crawlStatus", "Crawl statistics", crawled=opened, total=len(plan["pages"]),
        pending=1, failed=0, excluded=0, limit={"max": settings["pageLimit"], "hit": hit},
        pendingPages=[json.dumps({"url": url, "seedId": 0})])
    row = {"id": str(opened), "url": url, "title": one.get("title", ""), "loadState": 4,
           "ts": "2027-01-02T10:00:00.500Z", "seed": depth == 0, "depth": depth}
    if one.get("status", 200):
        for answer in [*one.get("before", []), one]:
            record(answer if answer is not one else {**one, "url": one.get("end", url)})
        row |= {"mime": one.get("mime", "text/html"), "status": one.get("status", 200)}
    if "text" in one:
        row["text"] = one["text"]
    if "final" in one:
        text_records.write_record(text_records.create_warc_record(f"urn:textFinal:{url}",
            "resource", payload=BytesIO(one["final"].encode()), warc_content_type="text/plain"))
    add("pages/pages.jsonl" if depth == 0 else "pages/extraPages.jsonl", row)
    done.append(url)
    for extra in one.get("loads", []):
        record({"dest": "image", **extra})
    for message, details in one.get("lost", []):
        say("warn", "recorder", message, **{**details, "page": url, "workerid": 0})
if plan.get("hang") and not saved:
    print("waiting", flush=True)
    while not (HOME / "signals").exists():
        time.sleep(0.02)
    save_state()
    sys.exit(11)
if not plan.get("no_state"):
    save_state()
if "raw" in plan:
    print(plan["raw"], flush=True)
main.close()
texts.close()
if plan.get("torn") and not saved:
    with open(main.name, "ab") as file:
        file.write(b"\x1f\x8b\x08\x00half of a record")
sys.exit(code if not saved else plan.get("then", 0))
"""

DOCKER = {
    "Client": {"Version": "29.8.2", "Os": "darwin", "Arch": "arm64"},
    "Server": {"Version": "29.8.2", "Os": "linux", "Arch": "arm64"},
}
PODMAN = {"Client": {"Version": "5.7.1", "Os": "linux", "OsArch": "linux/amd64"}}


class FakeEngine:
    """The program ``name`` in a folder of its own, and what it was asked to do."""

    def __init__(self, folder: Path, name: str = "docker", version: Any = None) -> None:
        self.home = folder / f"{name}-home"
        self.home.mkdir(parents=True)
        self.bin = folder / f"{name}-bin"
        self.bin.mkdir()
        self.say(version=version or (PODMAN if name == "podman" else DOCKER))
        script = self.bin / name
        source = ENGINE.replace("__HOME__", repr(str(self.home)))
        script.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        script.chmod(0o755)
        if sys.platform == "win32":
            command = script.with_name(f"{name}.cmd")
            command.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
            script = command
        self.path = script

    def say(self, **about: Any) -> None:
        """What the engine says of itself: ``version``, ``silent``, ``offline``."""
        path = self.home / "engine.json"
        known = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        path.write_text(json.dumps({**known, **about}), encoding="utf-8")

    @property
    def images(self) -> list[str]:
        path = self.home / "images.json"
        found: list[str] = json.loads(path.read_text()) if path.is_file() else []
        return found

    def has(self, *images: str) -> None:
        (self.home / "images.json").write_text(json.dumps(images))

    def site(self, *pages: dict[str, Any], **plan: Any) -> None:
        text = json.dumps({"pages": pages, **plan})
        (self.home / "site.json").write_text(text, encoding="utf-8")

    @property
    def calls(self) -> list[list[str]]:
        path = self.home / "calls.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        return [json.loads(line) for line in lines]

    @property
    def runs(self) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "run"]


__all__ = ["DOCKER", "PODMAN", "FakeEngine"]
