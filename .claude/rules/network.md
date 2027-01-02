---
paths:
  - "packages/maruvan-core/src/maruvan_core/http.py"
  - "packages/maruvan-core/src/maruvan_core/netconfig.py"
  - "packages/maruvan-core/src/maruvan_core/pacing.py"
  - "packages/maruvan-core/src/maruvan_core/bandwidth.py"
  - "packages/maruvan-core/src/maruvan_core/gate.py"
  - "packages/maruvan-core/src/maruvan_core/errors.py"
  - "packages/maruvan-core/src/maruvan_core/context.py"
  - "tests/breaking_server.py"
  - "tests/http_server.py"
  - "tests/socks_server.py"
  - "tests/test_shared_pacing.py"
  - "tests/test_bandwidth.py"
  - "tests/bandwidth_fixture.py"
  - "tests/test_blocks.py"
  - "tests/test_broken_answers.py"
  - "tests/refusing.py"
  - "tests/test_refused_requests.py"
  - "tests/test_ip_families.py"
  - "tests/test_unreachable.py"
  - "tests/test_tls_verify.py"
---

# Requests, refusals and failures of the network

## Rate

Per-host rate (`pacing.py`, FR-NET-15): strategies wait with `ctx.pace(url, interval)` (or
`HostLimiter`, which uses `ctx.pacer`); the turns are shared by all processes through
`pacing.sqlite` in the user cache (`MARUVAN_PACING_FILE`, a temporary file in tests).

## Bandwidth limit

ADR-0069, FR-NET-07. `bandwidth.shared()` is the limit of the computer: whoever reads from the network reads at most `read_size()`
and calls `take(len(data))` (`take_blocking` in a thread) after it. The turns are in `pacing.sqlite` under `LINE`. `check()` raises
for a wrong value and belongs to the start of a command, but not for a file that is broken elsewhere (`unreadable`, a warning of the
runner), because a run with `--storage` does not need it (FR-STO-14); `rate()` never raises and looks at the file every few seconds.

- `HttpSession` counts by itself (`_HeldBack`, the outermost change of the network backend: a new one goes below it). The wait is
  outside the read timeout, and `_held_back` takes it off the time of an answer. FTP and Telethon call `take` themselves, and so
  must a strategy with a connection of its own.
- A program that loads something goes through `Gate`: `Tool.run` does that by itself (`lead` changes the proxy variables), the browser in
  `Session`, Browsertrix in its strategy. `run_sync` and `run_container` do not. Without a limit there is no gate and nothing changes.
- `way(None)` connects to the sites, `way(proxy)` is a port that leads to that proxy. The environment of a program may have a proxy for http alone.
- The browser gets SOCKS5, because it writes other requests for an HTTP proxy. It sees neither the address of a server nor the reason of a
  failure then: `Session.address_of` and `Session.explain` ask the gate. Use them instead of `response.server_addr()` and the text of an error.
- A cut connection has to reach the program as a reset (`_break_off`): `transport.abort()` alone is a plain end, and an answer without a length
  would look whole.
- `public=True` refuses addresses of the user's network, for a program in a container. The browser is judged by its strategy, as without the gate.

Tests: `Counted` of `tests/bandwidth_fixture.py` sets a limit and counts without the waits. After a change of the gate also run the suites of the browser
strategies with `MARUVAN_BANDWIDTH=200MB`, which sends every test through it.

## IPv6 and IPv4

The connection library takes the first address that accepts, IPv6 before IPv4. `_EitherFamily` of `http.py` goes
on over IPv4 when the TLS handshake over IPv6 breaks off (FR-NET-13, ADR-0067), and keeps the host in
mind. Not with a proxy, `host_overrides`, `ip_family` or `bind_address`, and never to an internal
address when the first one was not. Tests in `tests/test_ip_families.py`.

## Refusals

The runner keeps the partial capture of a resumable strategy on `Blocked` (exit 7) so the same
command continues.

Refusals (FR-JOB-15): raise `ctx.http.refusal(url, status)` for 401, 403, 429 and 451. 403 and 451
are `Blocked` with a proxy hint, 401 and a 403 to a login `AccessDenied`; an API that names the
missing right is `AccessDenied` with its words, a used-up API quota `QuotaExceeded`.
`Blocked.nothing_saved` drops the partial capture when the first request is refused.

No other error of a resumed run drops it, whatever the class: the source may be gone, and the capture
its only copy. In a new run a 4xx that ends it drops nothing either once something is saved:
`nothing_saved` is `False` for the rest of a file (`_raise_for_status`), for a wiki that has named a
page and for a Telegram account that is `started`. Tests in `tests/test_refused_requests.py`.

`error_class` of the exception goes into the result, the `finished` event and the job. Tests in
`tests/test_blocks.py`.

## Failures

Failures of the network (FR-JOB-07): no `httpx.TransportError` leaves `HttpSession`. `_read` sends a
request again, of any method, when the body of its answer breaks off; `transport_failure` makes a
`ConnectionLost` (exit 1) or, without a connection, an `Unreachable` (exit 8). `BrokenOff` is the
`ConnectionLost` of an answer that had begun: a crawl does not take it for the silence of a host that
has answered before, because some networks cut only large files (`Crawl._host_failed`). The runner keeps the
partial capture on both, unless the run was new and got no answer (`nothing_saved`). A strategy must
not take a `ConnectionLost` for a wrong address of an API (`UsageError`), and one item that never
comes whole must not stop every run: `_lose` of `storage.s3.public` and `cloud.nextcloud.public`
leaves it out, and after `MAX_LOST` in a row puts them back and ends the run. Tests in
`tests/test_broken_answers.py` with `tests/breaking_server.py`, a server in front of any fake one.

A body that is not in its `Content-Encoding` (`httpx.DecodingError`) is a `MaruvanError` at once:
the server would send the same again. What goes into WARC is read with `aiter_raw`, never decoded.
