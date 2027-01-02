"""The bandwidth limit of the user, common to all captures (FR-NET-07, ADR-0069)."""

from __future__ import annotations

import asyncio
import socket
import struct
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx
import pytest

from bandwidth_fixture import RATE, Counted
from maruvan_core import bandwidth, settings
from maruvan_core.bandwidth import BANDWIDTH_ENV, Bandwidth, configured_bandwidth
from maruvan_core.context import JobContext
from maruvan_core.errors import UsageError
from maruvan_core.events import Emitter
from maruvan_core.exitcodes import ExitCode
from maruvan_core.gate import Gate
from maruvan_core.http import HttpSession
from maruvan_core.pacing import PACING_ENV, HostPacer
from maruvan_core.package import PackageWriter
from maruvan_core.runner import RunRequest, RunResult, run_project
from maruvan_core.tools import Tool, ToolSpec
from socks_server import serve_socks5

BIG = 1_000_000
needs_posix = pytest.mark.skipif(sys.platform == "win32", reason="the fake tools are scripts")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: ClassVar[list[tuple[str, dict[str, str]]]] = []

    def do_GET(self) -> None:
        self.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        size = BIG if self.path == "/big" else 5
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        self.wfile.write(b"x" * size)

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(BIG if self.path == "/big" else 5))
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    # a proxy of the system would take the requests to this computer
    for name in ("http", "https", "all", "no"):
        monkeypatch.delenv(f"{name}_proxy", raising=False)
        monkeypatch.delenv(f"{name.upper()}_PROXY", raising=False)
    monkeypatch.setattr("urllib.request.getproxies", dict)
    monkeypatch.setattr(Handler, "seen", [])
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Counted:
    return Counted(monkeypatch, tmp_path)


def write_settings(text: str) -> None:
    path = settings.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --- the setting ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "rate"),
    [
        ("5MB", 5_000_000),
        ("5 MB/s", 5_000_000),
        ("20Mbit", 2_500_000),
        ("1.5MiB", 1_572_864),
        ("1000000", 1_000_000),
        ("0", None),
    ],
)
def test_fr_net_07_the_limit_in_the_settings_and_the_environment(
    value: str, rate: int | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(settings.SETTINGS_ENV, str(tmp_path / "config.yaml"))
    assert configured_bandwidth() is None
    write_settings(f"language: en\nbandwidth: {value}\n")
    assert configured_bandwidth() == rate
    monkeypatch.setenv(BANDWIDTH_ENV, "3MB")
    assert configured_bandwidth() == 3_000_000  # it goes before the file
    write_settings("bandwidth: 1MB\n")
    monkeypatch.setenv(BANDWIDTH_ENV, value)
    assert configured_bandwidth() == rate


@pytest.mark.parametrize("value", ["fast", "5", "-5MB", "5 parrots", "true", "[1]"])
def test_fr_net_07_a_value_that_is_no_speed_stops_the_run(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    monkeypatch.setenv(settings.SETTINGS_ENV, str(tmp_path / "config.yaml"))
    write_settings(f"bandwidth: {value}\n")
    with pytest.raises(UsageError, match=r"config\.yaml: bandwidth is (no speed|too low)"):
        configured_bandwidth()
    result, _ = run(tmp_path, f"{site}/small")
    assert result.exit_code == ExitCode.USAGE and "5MB" in result.message
    assert Handler.seen == []


def test_fr_sto_14_a_broken_settings_file_says_that_no_limit_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    """With ``--storage`` a run needs nothing of the file, and goes on without it."""
    monkeypatch.setenv(settings.SETTINGS_ENV, str(tmp_path / "config.yaml"))
    write_settings("bandwidth: 1MB\nstorge: /disk\n")
    result, events = run(tmp_path, f"{site}/small")
    assert result.exit_code == 0, result.message
    [warning] = [e["message"] for e in events if e["event"] == "warning"]
    assert warning.startswith("no bandwidth limit holds") and "unknown settings: storge" in warning
    # a limit that was known holds on
    limit = Bandwidth(configured=configured_bandwidth)
    write_settings("bandwidth: 1MB\n")
    assert limit.check() == 1_000_000
    write_settings("bandwidth: [1\n")
    assert limit.check() == 1_000_000 and limit.unreadable


def test_fr_net_07_the_limit_changes_while_a_capture_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(settings.SETTINGS_ENV, str(tmp_path / "config.yaml"))
    now = [0.0]
    limit = Bandwidth(clock=lambda: now[0])
    assert limit.rate() is None and limit.read_size() == 65536
    write_settings("bandwidth: 100KB\n")
    assert limit.rate() is None  # the file is not read at every chunk
    now[0] = 6
    assert limit.rate() == 100_000 and limit.read_size() == 10_000
    write_settings("bandwidth: quick\n")
    now[0] = 12
    assert limit.rate() == 100_000  # a mistake does not let the capture go
    assert "the bandwidth limit stays as it was" in caplog.text
    write_settings("storage: /nowhere\n")
    now[0] = 18
    assert limit.rate() is None


# --- the line of all processes --------------------------------------------------------------


def test_fr_net_07_processes_share_the_limit(tmp_path: Path) -> None:
    now = 1_000_000.0
    path = tmp_path / "pacing.sqlite"

    def process() -> Bandwidth:
        return Bandwidth(lambda: HostPacer(path, clock=lambda: now), configured=lambda: 1_000_000)

    def waits(one: Bandwidth, size: int) -> float:
        batch = one._batch(size)
        return 0.0 if batch is None else one._reserve(*batch)

    first, second = process(), process()
    assert waits(first, 150_000) == 0.0  # too little for a turn
    assert waits(first, 150_000) == 0.0  # the first turn: it holds the line for 0.3 s
    assert waits(second, 500_000) == pytest.approx(0.3)
    assert waits(first, 200_000) == pytest.approx(0.8)
    first.close()
    second.close()


def test_fr_net_07_requests_keep_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    monkeypatch.setenv(PACING_ENV, str(tmp_path / "pacing.sqlite"))
    monkeypatch.setenv(BANDWIDTH_ENV, "2MB")

    async def load(**options: Any) -> tuple[float, list[str | None]]:
        async with HttpSession(user_agent="t", **options) as http:
            start = time.monotonic()
            answers = await asyncio.gather(*(http.capture(f"{site}/big") for _ in range(2)))
            for answer in answers:
                answer.body_path.unlink()
            assert sum(answer.size for answer in answers) == 2 * BIG or options
            return time.monotonic() - start, [answer.truncated for answer in answers]

    seconds, _ = asyncio.run(load())
    assert seconds > 0.6  # 2 MB, of which the first fifth of a second and the last are free
    # the wait for our own limit is not the time of the server (FR-NET-09)
    seconds, cut = asyncio.run(load(response_timeout=0.3))
    assert seconds > 0.6 and cut == [None, None]


def test_fr_net_07_every_way_to_a_site_is_counted(counted: Counted, site: str) -> None:
    async def load(url: str, **options: Any) -> None:
        async with HttpSession(user_agent="t", **options) as http:
            answer = await http.capture(url)
            assert answer.size == BIG
            answer.body_path.unlink()

    port = urlsplit(site).port
    asyncio.run(load(f"{site}/big"))
    assert counted.bytes >= 0.8 * BIG
    asyncio.run(load(f"{site}/big", local_address="127.0.0.1"))
    assert counted.bytes >= 1.6 * BIG
    fixed = {"site.test": "127.0.0.1"}
    asyncio.run(load(f"http://site.test:{port}/big", host_overrides=fixed))
    assert counted.bytes >= 2.4 * BIG
    with serve_socks5() as (proxy, _):
        asyncio.run(load(f"{site}/big", proxy=proxy))
    assert counted.bytes >= 3.2 * BIG


# --- the gate -------------------------------------------------------------------------------


async def fetch(proxy: str, url: str) -> httpx.Response:
    async with httpx.AsyncClient(proxy=proxy, trust_env=False, timeout=10) as client:
        return await client.get(url)


def test_fr_net_07_a_program_loads_through_the_gate(counted: Counted, site: str) -> None:
    async def main() -> None:
        async with Gate() as gate:
            assert gate.limited
            http = await gate.way(None)
            socks = await gate.way(None, scheme="socks5")
            assert urlsplit(http).port == urlsplit(socks).port
            assert (await fetch(http, f"{site}/big")).content == b"x" * BIG
            path, headers = Handler.seen[-1]
            assert path == "/big" and not any("proxy" in name for name in headers)
            assert counted.bytes >= 0.8 * BIG
            assert (await fetch(socks, f"{site}/big")).content == b"x" * BIG
            assert counted.bytes >= 1.6 * BIG
            assert gate.address_of(f"{site}/any") == "127.0.0.1"
            assert gate.address_of("http://other.test/") is None
            tunnel = await tunnelled(http, site)
            assert tunnel.startswith(b"HTTP/1.1 200 ") and b"xxxxx" in tunnel
        with pytest.raises(httpx.ConnectError):
            await fetch(http, site)  # closed with the program

    asyncio.run(main())


async def tunnelled(proxy: str, url: str) -> bytes:
    """What ``curl`` does for https: CONNECT, and then bytes of its own."""
    parts, target = urlsplit(proxy), urlsplit(url).netloc
    account = httpx.BasicAuth(parts.username or "", parts.password or "")
    request = next(account.auth_flow(httpx.Request("GET", url)))
    reader, writer = await asyncio.open_connection(parts.hostname, parts.port)
    line = f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
    writer.write(f"{line}Proxy-Authorization: {request.headers['authorization']}\r\n\r\n".encode())
    answer = await reader.readuntil(b"\r\n\r\n")
    if answer.startswith(b"HTTP/1.1 200"):
        writer.write(f"GET /small HTTP/1.1\r\nHost: {target}\r\nConnection: close\r\n\r\n".encode())
        answer = await reader.read(-1)
    writer.close()
    return answer


def test_fr_net_07_the_gate_is_for_one_program(counted: Counted, site: str) -> None:
    async def main() -> None:
        async with Gate() as gate, Gate(open_socks=True) as browser:
            way = await gate.way(None)
            port = urlsplit(way).port
            assert (await fetch(f"http://127.0.0.1:{port}", site)).status_code == 407
            assert (await fetch(f"http://maruvan:x@127.0.0.1:{port}", site)).status_code == 407
            for account in ("", "maruvan:x@"):
                with pytest.raises(httpx.ProxyError):
                    await fetch(f"socks5://{account}127.0.0.1:{port}", site)
            # a browser knows no password for SOCKS5; a web page cannot speak it
            port = urlsplit(await browser.way(None, scheme="socks5")).port
            assert (await fetch(f"socks5://127.0.0.1:{port}", site)).status_code == 200
            with pytest.raises(httpx.RemoteProtocolError):
                await fetch(f"http://127.0.0.1:{port}", site)

    asyncio.run(main())
    assert len(Handler.seen) == 1


def test_fr_net_07_what_the_gate_does_not_reach(
    counted: Counted, site: str, refused_port: int
) -> None:
    async def main() -> None:
        nowhere = f"http://127.0.0.1:{refused_port}/"
        async with Gate() as gate:
            way = await gate.way(None)
            with pytest.raises(httpx.RemoteProtocolError):  # no answer that the site never gave
                await fetch(way, nowhere)
            assert gate.failure_of(nowhere) == "CONNECTION_REFUSED"
            assert (await tunnelled(way, nowhere)).startswith(b"HTTP/1.1 502 ")
            with pytest.raises(httpx.ProxyError):
                await fetch(await gate.way(None, scheme="socks5"), "http://no-such-name.invalid/")
            assert gate.failure_of("http://no-such-name.invalid/") == "NAME_NOT_RESOLVED"
            assert gate.failure_of(site) is None

    asyncio.run(main())


def test_an_answer_that_the_network_cut_does_not_look_whole(
    counted: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has no length: only the way the connection ends says that there was more."""

    async def cut(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\na beginning")
        await writer.drain()
        await asyncio.sleep(0.1)
        reset = struct.pack("ii", 1, 0)
        writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, reset)
        writer.transport.abort()

    async def main() -> None:
        async with await asyncio.start_server(cut, "127.0.0.1", 0) as server, Gate() as gate:
            port = server.sockets[0].getsockname()[1]
            for scheme in ("http", "socks5"):
                with pytest.raises(httpx.ReadError):
                    await fetch(await gate.way(None, scheme=scheme), f"http://127.0.0.1:{port}/")

    asyncio.run(main())


def test_fr_crw_02_a_public_site_does_not_lead_into_the_network_of_the_user(
    counted: Counted, site: str
) -> None:
    port = urlsplit(site).port

    async def main() -> None:
        names = {"host.docker.internal": "127.0.0.1"}
        network = {"host_overrides": {"site.test": "127.0.0.1"}}
        async with Gate(network, public=True, names=names) as gate:
            way = await gate.way(None, scheme="socks5")
            for host in ("127.0.0.1", "localhost", "host.docker.internal"):
                with pytest.raises(httpx.ProxyError):
                    await fetch(way, f"http://{host}:{port}/")
            assert Handler.seen == []
            # the address that the project names itself (FR-NET-12)
            assert (await fetch(way, f"http://site.test:{port}/")).status_code == 200

    asyncio.run(main())


def test_fr_net_02_the_gate_leads_to_the_proxy_of_the_user(counted: Counted, site: str) -> None:
    async def main(proxy: str) -> None:
        async with Gate({"proxy": proxy}) as gate:
            way = await gate.way(proxy)
            assert way.startswith("socks5://127.0.0.1:") and way != proxy
            assert (await fetch(way, f"{site}/big")).content == b"x" * BIG
            with_account = await gate.way("https://user:p%40ss@proxy.test:3129")
            # the gate speaks TLS with the proxy, and the program sends the account
            assert with_account.startswith("http://user:p%40ss@127.0.0.1:")

    with serve_socks5() as (proxy, targets):
        asyncio.run(main(proxy))
        assert targets == [("127.0.0.1", urlsplit(site).port)]
    assert counted.bytes >= 0.8 * BIG


def test_fr_net_07_the_variables_of_a_program(
    counted: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def led(env: dict[str, str]) -> tuple[dict[str, str], dict[str | None, int]]:
        async with Gate() as gate:
            await gate.lead(env)
            ports = {proxy: s.sockets[0].getsockname()[1] for proxy, s in gate._servers.items()}
            return env, ports

    def port(env: dict[str, str], name: str) -> int | None:
        assert env[name] == env[name.lower()]
        return urlsplit(env[name]).port

    monkeypatch.setattr("urllib.request.getproxies", dict)
    env, ports = asyncio.run(led({"PATH": "/bin", "NO_PROXY": "*"}))
    assert port(env, "HTTP_PROXY") == port(env, "HTTPS_PROXY") == ports[None]
    assert "NO_PROXY" not in env and env["PATH"] == "/bin"  # nothing goes past the limit

    http = "http://proxy.test:3128"
    env, ports = asyncio.run(led({"http_proxy": http, "NO_PROXY": "intra.test"}))
    assert port(env, "HTTP_PROXY") == ports[http] and port(env, "HTTPS_PROXY") == ports[None]
    assert env["NO_PROXY"] == "intra.test"
    env, ports = asyncio.run(led({"HTTP_PROXY": http, "HTTPS_PROXY": "__noproxy__"}))
    assert port(env, "HTTP_PROXY") == ports[http] and port(env, "HTTPS_PROXY") == ports[None]

    monkeypatch.setattr("urllib.request.getproxies", lambda: {"https": http})  # of the system
    env, ports = asyncio.run(led({}))
    assert port(env, "HTTPS_PROXY") == ports[http] and port(env, "HTTP_PROXY") == ports[None]

    monkeypatch.setenv(BANDWIDTH_ENV, "0")
    bandwidth.shared().check()
    assert asyncio.run(led({"HTTP_PROXY": http})) == ({"HTTP_PROXY": http}, {})


@needs_posix
def test_fr_net_07_what_a_tool_loads_is_counted(
    counted: Counted, site: str, tmp_path: Path
) -> None:
    program = tmp_path / "loader"
    program.write_text(
        f"#!{sys.executable}\nimport sys, urllib.request\n"
        "print(len(urllib.request.urlopen(sys.argv[1]).read()), urllib.request.getproxies())\n"
    )
    program.chmod(0o755)
    ctx = JobContext(
        "p",
        "c",
        None,  # type: ignore[arg-type]  # the adapter does not use the HTTP session
        Emitter(),
        package=PackageWriter(tmp_path / "captures" / "c"),
    )
    lines: list[str] = []
    tool = Tool(ToolSpec(name="loader"), str(program), "1")
    result = asyncio.run(tool.run([f"{site}/big"], ctx, on_line=lambda _, line: lines.append(line)))
    assert result.returncode == 0 and lines[0].startswith(f"{BIG} ")
    assert counted.bytes >= 0.8 * BIG
    # the password of the gate is not in the log
    log = ctx.require_package().path("logs/loader.log").read_text()
    assert "http://maruvan:<masked>@127.0.0.1:" in log


# --- a run ----------------------------------------------------------------------------------


def run(tmp_path: Path, url: str, **options: Any) -> tuple[RunResult, list[dict[str, Any]]]:
    path = tmp_path / "project.yaml"
    path.write_text(
        'maruvan: "1.0"\nkind: project\nname: limited\ntitle: Limited\n'
        f"description: A limit.\ntarget:\n  url: {url}\nstrategy:\n  id: file.http\n",
        encoding="utf-8",
    )
    events: list[dict[str, Any]] = []
    request = RunRequest(
        path=path, storage_root=tmp_path / "storage", events=Emitter(events.append), **options
    )
    return run_project(request), events


def test_fr_net_07_a_run_says_its_limit(counted: Counted, site: str, tmp_path: Path) -> None:
    result, events = run(tmp_path, f"{site}/big")
    assert result.exit_code == 0, result.message
    assert counted.bytes >= 0.8 * BIG
    said = [e["message"] for e in events if "download at most" in str(e.get("message"))]
    assert len(said) == 1 and "100.0 KB/s together" in said[0]


def test_fr_cli_04_the_time_of_a_plan_knows_the_limit(
    counted: Counted, site: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BANDWIDTH_ENV, str(RATE // 10))
    result, _ = run(tmp_path, f"{site}/big", dry_run=True)
    assert result.plan is not None
    assert result.plan["estimate"]["bytes"] == BIG and result.plan["estimate"]["seconds"] == 100
