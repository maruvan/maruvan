# Contributing to Maruvan

[Русская версия](../ru/development/README.md)

This section is for people who change Maruvan: fix bugs, add strategies, write plugins or
improve the documentation. The short version of the rules is in
[CONTRIBUTING.md](../../CONTRIBUTING.md); instructions for AI coding agents are in
[CLAUDE.md](../../CLAUDE.md) and, for one subject each, in `.claude/rules/`.

## Pages of this section

- [Architecture](architecture.md) — packages, the run flow, extension points.
- [Writing a strategy](writing-a-strategy.md) — the plugin API by example.
- [Testing](testing.md) — local servers, fixtures, rules for tests.
- [Documentation](documentation.md) — how the docs are organized and kept up to date.
- [Releasing](releasing.md) — version bump, checks, building and publishing on PyPI.
- [Telegram check on a real account](telegram-live-check.md) — the manual check of
  `telegram.channel.mtproto` (AC-08).

## Set up

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer. From the root of a
checkout:

```bash
uv sync
```

This installs all workspace packages in editable mode with the development tools. The CLI
is then available as `uv run maruvan`:

```bash
uv run maruvan describe --json
```

Browser tests and the strategies `web.page.browser` and `web.site.browser` need an installed Chrome, Edge or
Chromium; see [installation](../getting-started/installation.md). Without one, the browser
tests skip themselves.

## Checks

Every change must pass the same checks as CI:

```bash
uv run pytest
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Changes in `ui/` need Node.js and have checks of their own:
[the pages](architecture.md#the-pages).

- `mypy` runs in strict mode on the four packages with code (see `[tool.mypy]` in `pyproject.toml`).
- `ruff` checks the code, the tests and `scripts/`. It is not run on `docs/`.
- Line length is 100.

CI runs on Linux with Python 3.12 and 3.13: lint and type checks once, tests on both
versions (`.github/workflows/`). macOS and Windows runs are switched off for now.

## Rules

### Language

Code, comments, identifiers and commit messages are in English. The README and the user
and developer documentation in `docs/` are in English. The design documents (concept,
technical specification, strategy catalog, ADRs, tool specifications) are in Russian.
See [documentation](documentation.md#language).

### License and dependencies

Maruvan is licensed under `MIT OR Apache-2.0`. By submitting a change you agree that it is
licensed under both licenses (inbound = outbound).

A dependency imported by Maruvan code must use a license from the allow-list in
[ADR-0001](../adr/0001-license.md). GPL and AGPL tools are used only as separate programs,
run as subprocesses. For example, `import.mail` runs `readpst` through the external tool
adapter and never links to it.

`scripts/check_licenses.py` checks the licenses of all runtime dependencies of `maruvan`
and its extras against the allow-list, and `tests/test_packaging.py` runs it. After adding
or updating a dependency, regenerate the list shipped with the package:

```bash
uv run python scripts/check_licenses.py --write
```

### Requirements and decisions

- Requirements live in the [technical specification](../02-technical-specification.md)
  with IDs such as `FR-PRJ-05` or `FR-AUTH-04`. Mention the IDs a change implements in the
  commit message and, where useful, in test names.
- Architectural decisions are recorded as ADRs in [`docs/adr/`](../adr/README.md). An
  accepted ADR is not rewritten; a new ADR supersedes it. Write an ADR when a change picks
  between real alternatives that others will build on: a format, a dependency, a security
  rule, a product boundary.

### Contracts

Some interfaces are used by other programs and AI agents. Change them deliberately.

- **JSON Schemas** in [`schemas/`](../../schemas/README.md) are public contracts. Keep the
  examples in `tests/fixtures/` valid. A breaking change needs a new major version of the
  schema file; a minor version only adds optional fields.
- **The CLI.** Every command supports `--json` and exits with a code from
  `maruvan_core.exitcodes.ExitCode`. Exit codes and event types are part of the contract
  reported by `maruvan describe`; change them only together with the schemas and the docs
  ([machine interface](../reference/machine-interface.md)).
- **Output streams.** Human-readable output goes to stderr through
  `maruvan_cli/console.py`; results go to stdout. Core code and strategies emit `log`
  events instead of printing.

### Safety in code

Rate limits, the `robots.txt` policy, secret masking and the ban on bypassing protections
are enforced in the tool, not in prompts or documentation (FR-AGT-07). A change must not
weaken them. Never put secrets in project files, logs, WARC files or fixtures. See
[safety and ethics](../concepts/safety-and-ethics.md).

### Priorities

The CLI and the agents came first: 0.1 is the `maruvan` CLI and the agent skill, 0.2 the MCP
server and the Claude Code plugin ([ADR-0015](../adr/0015-cli-first.md)). Since 0.3, which
brings the interface in the browser, each release has one subject and finishes it
([ADR-0037](../adr/0037-smaller-releases.md)). See the [roadmap](../roadmap.md).

## Making a change

1. Find or write the requirement in the specification. For a new kind of source, check the
   [strategy catalog](../03-strategies.md) first.
2. Write the code with tests. Tests never touch real sites; see [testing](testing.md).
3. Run the checks above.
4. Update the documentation as the [checklist](documentation.md#when-you-change-the-code)
   says. If you changed a strategy or its options, regenerate the strategy reference:

   ```bash
   uv run python scripts/gen_strategy_reference.py
   ```

5. Write a commit message in English, in the Conventional Commits style used in the
   history (`feat:`, `fix:`, `docs:`, `test:`, `ci:`), with requirement IDs where they
   apply.
