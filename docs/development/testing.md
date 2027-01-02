# Testing

[Русская версия](../ru/development/testing.md)

Maruvan is tested with [pytest](https://docs.pytest.org/). All tests live in `tests/` at the
root of the repository and run offline: they start local servers or use fake transports
and never touch real sites.

## Running the tests

```bash
uv run python scripts/run_tests.py
```

The script runs every file of tests in a process of its own, several at a time, the slowest
first, and takes several minutes. It needs macOS or Linux; `uv run pytest` runs the same tests
one after another on any system.

- **All checkouts on a computer share its slots.** A process of tests starts when one of them
  is free, so two runs in two worktrees do not overload the computer: they take turns.
  `MARUVAN_TEST_SLOTS` sets the number, by default a little less than half of the cores (6 of
  14). A higher number is not always faster: many tests measure seconds and fail on a busy
  computer.
- **Files that failed run once more**, one at a time. What fails again makes the exit code 1.
  What failed only the first time is listed with its output: such a test depends on time or on
  chance.
- Name files, folders or tests to run only those, and options of pytest after them:
  `uv run python scripts/run_tests.py tests/test_serve.py tests/test_view.py -k token`.

Run one file or one test while you work:

```bash
uv run pytest tests/test_run_file_http.py
```

```bash
uv run pytest -k resume
```

The full set of checks that CI runs, including lint and types, is in the
[contributor guide](README.md#checks).

### On Windows

Run the tests there with `uv run pytest`, or file by file. Turn on long paths first
(`LongPathsEnabled`), and set `TZ=UTC` for `tests/test_feed.py`, or two of its tests are skipped.

- The fakes of external tools are scripts, which Windows does not start: the tests of Yandex Disk,
  WordPress and PST files are skipped.
- A test closes every file and database that it opens: Windows does not rename or delete a file that is
  open. `database()` in `tests/databases.py` closes a SQLite file, `with sqlite3.connect()` does not.
- A file of a finished capture is read-only, and Windows does not delete it before `chmod`.
- Compare paths as `Path`, not as text with `/`. `tests/windows.py` has the rest: links, the clock, and
  the mark for tests that take the disk away.

## Layout

| Path | Contents |
|---|---|
| `tests/test_*.py` | Tests, mostly one file per area: `test_cli.py`, `test_project.py`, `test_detect.py`, `test_resume.py`, one file per strategy (`test_web_site_http.py`, `test_storage_s3.py`, `test_wiki_mediawiki.py`, …) |
| `tests/conftest.py` | Shared fixtures, including `DummyStrategy`, a minimal strategy for plugin API tests |
| `tests/fixtures/` | Example documents of the public formats: `project-example.yaml`, `manifest-example.json`, `entity-example.json`, `detection-example.json`, `event-examples.jsonl` |
| `tests/*_server.py`, `tests/*_fixture.py` | Local servers and builders of test data (below) |
| `tests/test_docs.py` | Checks of the documentation (below) |

## Local servers and fixtures

Tests of strategies run real requests against small servers on `127.0.0.1`. Each server is
a context manager that yields its base URL.

| Module | What it imitates |
|---|---|
| `tests/http_server.py` | A website for `file.http`, `web.site.http` and `web.page.browser`: files, redirects, crawl traps, a login cookie that must never reach WARC, JavaScript pages, a Telegram preview, and `/range/<id>/data.bin` with `Range`, validators and dropped connections set by a `RangeRule` in `Handler.range_rules` (AC-11). `serve()` |
| `tests/app_site.py` | A site that JavaScript builds, for `web.site.browser`: every address gives the same empty page, and a script asks an API for its content. `AppSite().serve()` |
| `tests/ftp_server.py` | An FTP server with an in-memory tree that can act like old or difficult servers: no `MLSD`, DOS-style `LIST`, cp1251 names, no `REST`, dropped connections. `serve_ftp(config)` |
| `tests/s3_server.py` | An S3-compatible bucket: path and virtual-host addressing, `ListObjectsV2` or V1 only, MD5 ETags, refused listing, a 503 once, Glacier objects. `serve_s3(config)` |
| `tests/feed_fixture.py` | A site with an RSS feed of several pages, made from its entries, and the files that they attach. `FeedSite(pages).serve()` |
| `tests/container_fixture.py` | A fake Docker or Podman with a fake Browsertrix Crawler, which writes the files of a crawl that a test describes. `FakeEngine(folder).site(page, …)` |
| `tests/video_fixture.py` | A video site behind a fake `yt-dlp`, which answers from a file and notes what it was asked. `VideoSite(folder, monkeypatch)` |
| `tests/yandex_disk_server.py` | A fake public Yandex Disk API and a fake `ydiskarc` |
| `tests/wordpress_fixture.py` | A local WordPress REST API site and a fake `wparc` |
| `tests/nextcloud_server.py` | Nextcloud and ownCloud public shares over both WebDAV forms, with passwords, download bans, server checksums and prefixes. `serve_nextcloud(config)` |
| `tests/wiki_servers.py` | Fake MediaWiki, DokuWiki, Confluence, XWiki and Wiki.js that answer like their APIs. `serve_app(app)` |
| `tests/telegram_fixture.py` | The markup of a Telegram web preview (`t.me/s/`) with a test channel; served by `http_server.py` |
| `tests/telegram_desktop_fixture.py` | Exports of Telegram Desktop: one chat, a whole account, the older forms of `result.json`, and a ZIP file of a folder |
| `tests/tool_output_fixture.py` | Folders as wparc and ydiskarc write them, for the imports of their output |
| `tests/warc_fixture.py` | Web archives as other programs write them: WARC files compressed by record, as a whole, with xz or not at all, and WACZ files |
| `tests/mirror_fixture.py` | Mirrors of websites as HTTrack and wget write them, with the cache of HTTrack |
| `tests/takeout_fixture.py` | Small Google Takeout exports: ZIP, multi-part ZIP, TGZ and unpacked folders |
| `tests/mail_fixture.py` | Small mailboxes: mbox, Maildir, a Thunderbird profile, EML, EMLX and a fake PST with a fake `readpst` put first on `PATH` |

For code that only needs HTTP responses, such as detectors, tests pass
`httpx.MockTransport` to `HttpSession`:

```python
session = HttpSession(user_agent="test", transport=httpx.MockTransport(handler), retries=0)
```

`tests/test_detect.py` and `tests/test_wiki_detect.py` use this pattern.

## End-to-end strategy tests

A strategy test usually:

1. starts a local server;
2. writes a `project.yaml` into `tmp_path`;
3. calls `maruvan_core.runner.run_project(RunRequest(...))` with `storage_root` in
   `tmp_path`, an `Emitter` that collects events, and `http_backoff=0.0` so retries do not
   sleep;
4. checks the exit code, the BagIt bag (with the `bagit` library), `maruvan.json` against
   the `manifest` schema, entities against the `entity` schema, WARC records (with
   `warcio`), and that no secret reached the package.

`tests/test_run_file_http.py` is a short complete example. CLI behavior is tested through
`typer.testing.CliRunner` and `maruvan_cli.app.app`.

Resumable strategies need a test that interrupts a capture and runs it again; see
`tests/test_resume.py`. `tests/test_crawl_kill.py` does it for `web.site.http` with `kill -9`
and compares the capture with a site whose every URL is known (`tests/crawl_site.py`,
AC-04).

## Rules

- **Never hit real sites.** Use a local server or `httpx.MockTransport`. A test that needs
  the network is a bug.
- **Never use real credentials.** Tests set `MARUVAN_CREDENTIALS_DIR` to a folder in
  `tmp_path` (with `monkeypatch.setenv`), so the user's own browser profiles and
  certificates are never read or changed. Client certificates are made on the fly with
  [trustme](https://github.com/python-trio/trustme) (`tests/test_client_cert.py`).
- **No secrets in fixtures.** Test secrets are obvious markers, such as
  `SESSION_SECRET` in `tests/http_server.py`, and tests assert that they never appear in
  WARC files, manifests or logs.
- **Keep fixtures valid.** The examples in `tests/fixtures/` are validated against the
  schemas in `tests/test_schemas.py`. When a schema changes, update the examples.
- **Browser tests skip themselves** when Playwright cannot launch an installed Chrome, Edge
  or Chromium (`browser_available()` of `tests/browser_fixture.py`). They do not download a browser.
- **The view of a hostile page** (AC-21) is `tests/test_view.py`: a saved page tries every way
  to the page of Maruvan and to another host, which must see no connection. A new way out that
  you learn of belongs into its `WAYS_OUT`.
- **A site that is replayed** (AC-03) is `tests/test_replay.py`: it saves a site of 500 pages,
  switches the site off and compares every page in ReplayWeb.page with what the site had. When
  the crawl or the replay learns of a new difficulty of real sites, add it to this site.
- **The server of the interface** is `tests/test_serve.py`: requests go over HTTP to a running
  `Interface`, with real capture processes. A new path needs a test that it wants the token. Its
  time is measured on a large library without a further test (NFR-PERF-01), if it is a `GET`.
- **Keep the proxy of the shell out.** Maruvan obeys `HTTP_PROXY`, so a test that names its
  server `localhost` sets `NO_PROXY`. `127.0.0.1` needs it too on a computer with a proxy.
- **The pages of the interface** have two files. `tests/test_ui.py` needs no browser: all
  languages have every text and every plural form (AC-15), the types of the API and the built
  pages are up to date. `tests/test_ui_browser.py` goes the way of the user in a browser, from a
  link to a capture that opens when its source is switched off (AC-23), and runs axe-core on
  every screen. The checks that need npm packages skip themselves without `ui/node_modules`.
- **External tools are faked.** Tests never run real `readpst`, `wparc`, `ydiskarc`, `yt-dlp`, Docker or Podman: they
  use fake tools (`tests/tool_fixture.py`, `tests/mail_fixture.py`,
  `tests/wordpress_fixture.py`, `tests/yandex_disk_server.py`, `tests/video_fixture.py`,
  `tests/container_fixture.py`).
- **Name tests after requirements** where it helps: `test_fr_cli_11_queue_errors`,
  `test_fr_net_11_cookies_survive_a_resume`, `test_ac_05_content_from_javascript_and_lazy_loading`.
  The IDs come from the [technical specification](../02-technical-specification.md).
- **Tests are linted** like the code: ruff checks `tests/`. mypy checks only the
  packages, but tests use type hints too.

## Documentation checks

`tests/test_docs.py` keeps the documentation honest:

- the generated [strategy reference](../reference/strategies.md) must match the installed
  strategies; when it fails, run

  ```bash
  uv run python scripts/gen_strategy_reference.py
  ```

- relative links in `README.md`, `CONTRIBUTING.md`, `CLAUDE.md`, `.claude/rules/` and `docs/` must
  point to files and headings that exist;
- every pattern in the `paths` of a rule in `.claude/rules/` must match a file, and `CLAUDE.md`
  must stay under 200 lines.

See [documentation](documentation.md).
