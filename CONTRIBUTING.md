# Contributing to Maruvan

## License of contributions

Maruvan is licensed under `MIT OR Apache-2.0` (see [ADR-0001](docs/adr/0001-license.md),
[LICENSE-MIT](LICENSE-MIT), [LICENSE-APACHE](LICENSE-APACHE)). Contributions are accepted
on the same terms: by submitting a change you agree that it is licensed under both
licenses (inbound = outbound).

Dependencies imported by Maruvan code must use a license from the allow-list in
ADR-0001. GPL and AGPL tools are used only as separate programs.

## Development

Requirements: [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```bash
uv sync
```

```bash
uv run python scripts/run_tests.py
```

This runs all tests, several files at a time, on macOS and Linux
([how it works](docs/development/testing.md#running-the-tests)). `uv run pytest` runs them one
after another on any system.

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

```bash
uv run maruvan describe --json
```

## How changes are made

- Requirements live in `docs/02-technical-specification.md` and have IDs such as
  `FR-PRJ-05`. Mention the IDs a change implements in the commit message and in tests.
- Architectural decisions are recorded as ADRs in `docs/adr/`. An accepted ADR is not
  rewritten; a new ADR supersedes it.
- JSON Schemas in `schemas/` are public contracts. A breaking change needs a new major
  version of the schema file; a minor version only adds optional fields.
- Exit codes and event types are part of the CLI contract used by AI agents
  (`maruvan describe`). Change them only together with the schemas and the docs.
- A change that a user notices gets a file of its own in [`changes/`](changes/README.md), never an
  entry in `CHANGELOG.md`: pull requests that are open at the same time would edit the same lines.
- Documentation changes together with the code. After adding a strategy or changing its
  options, regenerate the strategy reference (the tests check that it is current):

  ```bash
  uv run python scripts/gen_strategy_reference.py
  ```

  How the documentation is organized and what to update for each kind of change:
  [docs/development/documentation.md](docs/development/documentation.md).
