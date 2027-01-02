# Maruvan — instructions for coding agents

Maruvan archives websites, Telegram channels, cloud folders and other resources into open
formats (WARC/WACZ, BagIt, JSON). Read `docs/01-concept.md` for the why and
`docs/02-technical-specification.md` for requirements. Decisions are in `docs/adr/`.

## Priorities

CLI and the agent skill come first (ADR-0015): release 0.1 is the `maruvan` CLI and the
skill, 0.2 the MCP server and the Claude Code plugin. From 0.3 on each release has one
subject and finishes it (ADR-0037): 0.3 the interface in the browser (`maruvan serve`), 0.4
viewers and search, 0.5 monitoring, 0.6 JavaScript sites and reliable captures (ADR-0057), 0.7
new sources, 0.8 the desktop app, 0.9 LLM, 0.10 social networks and clouds. The release of a
requirement is in the tables of the specification: do not build one of a later release, and do not
start GUI work, unless asked.

## Layout

How a part works is in the rule of its subject, `.claude/rules/<name>.md`. Claude Code loads a
rule when a file that its `paths` name is read or edited, not for `grep` or `sed -i`: read the rule
yourself before you plan a change of its subject, and when your tool does not load rules.

**A new note goes into the rule of its subject, not into this file.** What belongs to one source
goes into the rule of that source, also when it is about the history or incremental captures. A new
subject gets a file of its own, with `paths` that name its code and its tests, and a line below.
Only what every session needs belongs here, such as a safety rule, because a rule is not loaded
until one of its files is opened. `tests/test_docs.py` checks the limit of this file (200 lines),
the limit of a rule (40,000 characters), and that every pattern matches a file.

- `schemas/` — package `maruvan-schemas`: JSON Schemas (public contracts).
- `packages/maruvan-core/` — data model, project format, plugin API, describe, `cite.py`
  (citation lines of captures, FR-CLI-10).
  - `runs.md` — `runner.py`: the flow of `maruvan run`, resume, limits, disk space.
  - `packages.md` — the capture package: names, WACZ layout, read-only files, import.
  - `network.md` — requests: the rate per host, the bandwidth limit, refusals, failures of the network.
  - `credentials.md` — browser profiles, certificates, passwords, API keys, cookies of a login.
  - `detection.md` — detectors, drafts of projects, the recommendation of a strategy.
  - `plugins-and-tools.md` — the registry of plugins, external tools and their installation.
  - `normalizers.md` — entities built again from the raw layer, contents that are only in WARC.
  - `projects.md` — templates, upgrades and edits of project files, renaming.
  - `storage.md` — the storage folder and moving it, files shared by captures, disk space.
  - `keep.md` — which captures stay, the trash.
  - `catalog.md` — `maruvan.db`: jobs, the queue, the worker, integrity checks, annotations.
  - `schedules.md` — schedules and notifications.
  - `history.md` — what changed between captures, comparison, a project in time.
  - `incremental.md` — chains of captures that save only what changed.
  - `search.md` — the search index, queries, the text of documents.
  - `viewer-and-export.md` — `maruvan view`, `maruvan export`, and the player in
    `packages/maruvan-replay/`.
- `packages/maruvan-replay/` — ReplayWeb.page under AGPL-3.0-or-later (ADR-0038). Never edit or
  import it.
- `packages/maruvan-strategies/` — built-in strategies, registered via the `maruvan.strategies`
  entry point group.
  - `crawl.md` — `web.site.http`, and what `web.site.browser` shares with it.
  - `browser.md` — `web.site.browser`, `web.page.browser`.
  - `browsertrix.md` — `web.site.browsertrix`.
  - `telegram.md`, `wikis.md`, `wordpress.md` — `telegram.*`, `wiki.*`, `cms.wordpress.api`.
  - `feeds.md` — `feed.rss`: RSS, Atom, podcasts.
  - `video.md` — `video.ytdlp`: videos, channels, playlists.
  - `file-storages.md` — `file.http`, `storage.*`, `cloud.*`.
  - `local-imports.md` — `import.mail`, `import.google.takeout`, `import.warc`, `import.mirror`,
    `import.telegram_desktop`, `import.wparc`, `import.ydiskarc`.
- `packages/maruvan-cli/` — package `maruvan`, the CLI (Typer). Thin layer over the core.
  - `cli.md` — output and questions of the commands.
  - `mcp.md` — `mcp/`: the MCP server `maruvan mcp`.
  - `interface.md` — `serve/` and `ui/`: the server and the pages of `maruvan serve`.
- `ui/` — the pages of `maruvan serve` (ADR-0040), built into `serve/ui/`, which is committed.
- `integrations/agent/` — the agent skill and the Claude Code plugin: `skill-and-plugin.md`.
- `tests/` — pytest; fixtures in `tests/fixtures/`.
- `scripts/`, `docs/` — maintenance scripts and the documentation: `scripts-and-docs.md`.

Planned, not created yet: `desktop/`; `packages/maruvan-server` waits for 1.0. The MCP server
lives in `packages/maruvan-cli/src/maruvan_cli/mcp/`.

## Commands

```bash
uv sync
uv run python scripts/run_tests.py
uv run pytest tests/test_cli.py
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run maruvan describe --json
uv run python scripts/gen_strategy_reference.py
uv run python scripts/sync_plugin_skill.py
uv run python scripts/build_skill_archive.py
uv run python scripts/check_licenses.py --write
uv run python scripts/gen_api_types.py
uv run python scripts/changelog.py
cd ui && npm run check && npm test && npm run build
```

## Rules

- Code, comments, identifiers, commit messages, README and the user and developer docs in
  `docs/` are in English. Design docs (concept, spec, strategy catalog, ADRs, tool specs,
  research) are in Russian.
- Docs change with the code (`docs/development/documentation.md`): a new strategy or option
  means regenerating `docs/reference/strategies.md` (tests check it) and updating its guide;
  a CLI change updates `docs/reference/cli.md`. Every docs page changes together with its
  Russian translation in `docs/ru/`, and `README.md` with `README.ru.md`. Mark unreleased
  features "Planned (0.x)".
- What a user notices gets a file of its own, `changes/<what-changed>.md` (`changes/README.md`), never an
  entry in `CHANGELOG.md`, because sessions work at the same time. A change of something not released yet
  edits its file. Only a release writes the changelog: `scripts/changelog.py --release`
  (`tests/test_changelog.py`).
- Python 3.12+, `mypy --strict` must pass, ruff must pass. Do not run ruff on `docs/`.
- Run the full suite, and any large part of it, only with `uv run python scripts/run_tests.py
  [FILES] [OPTIONS OF PYTEST]`, never with `uv run pytest` alone or a parallel runner of your own.
  All worktrees share its slots (`MARUVAN_TEST_SLOTS`, 6 on 14 cores), so a run may wait for those of
  other sessions: let it wait, do not raise the number and do not stop their processes. It takes
  several minutes, so run it in the background. It runs failed files once more, alone; name in the
  pull request what it says failed only the first time. `uv run pytest FILE` is for a file or two.
- Reference requirement IDs (`FR-PRJ-05`, `FR-AGT-01`) in commits and test names where useful.
- Schemas in `schemas/` are contracts: keep examples in `tests/fixtures/` valid, bump the
  schema version for breaking changes.
- Every CLI command supports `--json` and uses `maruvan_core.exitcodes.ExitCode`.
- Safety lives in the tool, not in prompts (FR-AGT-07): rate limits, robots policy,
  secret masking and the ban on bypassing protections are enforced in code.
- Never put secrets in project files, logs, WARC or fixtures.
- Tests use a local HTTP server (`tests/http_server.py`) or `httpx.MockTransport`; never hit real
  sites in tests. Tests never use the real credentials folder. Telegram, external tools and the
  keyring have a fake in `tests/` too.
- `languages.py` (ADR-0048): the five languages of the interface and that of a locale. A text of the
  core or a strategy is written in en and ru where it is used; hy, fr and de are in
  `locales/<language>.json` by the English text, a text with a value as a template. A changed or new
  text goes into all three catalogs (`tests/test_languages.py`); `describe` stays in en and ru.
- Emit `log` events (`info` milestones, `debug` details) from the core and strategies instead of
  printing.
- Dependencies: only licenses from the ADR-0001 allow-list; GPL/AGPL tools only as subprocesses.
  A new or updated runtime dependency means `scripts/check_licenses.py --write`.
- Packaging (`docs/development/releasing.md`): the four packages share one version, kept in
  their `pyproject.toml` files, `maruvan_core.__version__` and the skill's `metadata.version`;
  internal dependencies are pinned with `==` to it. `tests/test_packaging.py` checks this.
