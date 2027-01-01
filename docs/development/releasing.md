# Releasing

[Русская версия](../ru/development/releasing.md)

How a version of Maruvan is prepared and published on PyPI. Maintainers prepare the
release in a pull request; the owner of the PyPI projects publishes it with their own
token and pushes the tag. Coding agents prepare releases but never publish, tag or handle
tokens.

## What is released

Five packages are released together, with one version:

| Package | Folder | Contents |
|---|---|---|
| `maruvan-schemas` | `schemas/` | JSON Schemas of the formats |
| `maruvan-core` | `packages/maruvan-core/` | data model, project format, plugin API |
| `maruvan-strategies` | `packages/maruvan-strategies/` | built-in strategies, detectors, tool specs |
| `maruvan-replay` | `packages/maruvan-replay/` | ReplayWeb.page, unmodified, under AGPL-3.0-or-later; the extra `view` installs it ([ADR-0038](../adr/0038-local-view.md)) |
| `maruvan` | `packages/maruvan-cli/` | the command line tool; extras `browser`, `telegram`, `mcp` and `view` |

The root project `maruvan-workspace` is the development workspace and is never published;
`uv build --all-packages` skips it.

The version lives in eight places, and `tests/test_packaging.py` fails when they differ:

- `version` in the five `pyproject.toml` files;
- `__version__` in `packages/maruvan-core/src/maruvan_core/__init__.py`;
- `metadata.version` of the agent skill in `integrations/agent/skill/SKILL.md` (then copy
  the skill into the plugin with `uv run python scripts/sync_plugin_skill.py`);
- `version` of the Claude Code plugin in `integrations/agent/plugin/.claude-plugin/plugin.json`.

The packages pin each other with `==` to that version, so an installation never mixes
packages of different releases. The pins change with the version; `uv.lock` records the
version too, so run `uv lock` after a bump.

Each package except `maruvan-replay` ships `LICENSE-MIT` and `LICENSE-APACHE` (copies of the
files at the root of the repository) as `License-File` entries; `maruvan-strategies` also ships the license of
the grab-site ignore sets, and `maruvan` ships `THIRD_PARTY_LICENSES`, the list of its
runtime dependencies and their licenses (NFR-LIC-02). The npm packages inside the pages
of the interface are in that list too, and `serve/ui/licenses.txt` has the texts of their
licenses. `maruvan-replay` ships the license of
ReplayWeb.page and the links to the source of the exact versions. To take a newer
ReplayWeb.page, a person downloads its npm archive and runs `scripts/vendor_replay.py`, which
says how; then update the versions in the README of the package and run the tests of
`tests/test_view.py` with a browser (AC-21).

## Owner decisions

- **The repository stays public.** The `[project.urls]` of every package point at
  `https://github.com/maruvan/maruvan`, and the README of `maruvan`, the PyPI page of the
  project, links to its documentation there. If the repository is ever made private, change
  the URLs first.
- **PyPI projects.** The names `maruvan`, `maruvan-core`, `maruvan-strategies` and
  `maruvan-schemas` were registered by the upload of 0.1.1 on 2026-12-06. Upload with one
  token per project, not an account-wide token. `maruvan-replay` was registered
  by the upload of 0.3.0 on 2026-12-25. A new package is registered by its first upload, which a
  token of another project cannot do. Trusted publishing from GitHub Actions is not possible while
  Actions are switched off for the account.

## Prepare the release

Do these steps in one pull request from `main`.

1. Set the new version, for example `0.1.1`, in the eight places listed above, then update
   the lock file:

   ```bash
   uv lock
   ```

2. Make the section of the version in [`CHANGELOG.md`](../../CHANGELOG.md):

   ```bash
   uv run python scripts/changelog.py --release 0.1.1
   ```

   It takes the entries under `Unreleased` and the files of
   [`changes/`](../../changes/README.md), deletes these files, leaves `Unreleased` empty and
   updates the link references at the end. The entries come in the order of the file names: put
   the important ones first, join those about one thing, and write a sentence or two under the
   heading about what the release is for.

   When a release is made from another branch, such as `release-0.5`, `main` gets its section too:
   copy it there and delete the files of its changes, or the next release names them again.

3. Update the documentation as the release row of the
   [documentation checklist](documentation.md#when-you-change-the-code) says: the
   roadmap, the version line in `docs/README.md`, the **Planned** markers that are now done
   and the [installation](../getting-started/installation.md) page.

4. Run the checks:

   ```bash
   uv sync --locked
   ```

   ```bash
   uv run python scripts/run_tests.py
   ```

   ```bash
   uv run ruff check . && uv run ruff format --check . && uv run mypy
   ```

   `run_tests.py` runs [all tests](testing.md#running-the-tests). It names tests that failed only
   the first time: find out why before you release. The tests include the license check.
   Run it on its own after a dependency changed; with `--write` it updates `THIRD_PARTY_LICENSES`:

   ```bash
   uv run python scripts/check_licenses.py
   ```

   Measure the memory of a crawl of a million URLs (NFR-PERF-06), on macOS or Linux. It takes
   about two minutes and 6 GB of temporary space, and fails above 500 MB:

   ```bash
   uv run python scripts/measure_crawl_memory.py
   ```

   Measure the search in five million documents (NFR-PERF-08). It takes about five minutes and 5 GB
   of temporary space, and fails when 5% of the searches take longer than a second. Let nothing
   else run meanwhile:

   ```bash
   uv run python scripts/measure_search.py --documents 5000000
   ```

   Measure the recognition of the reference links (AC-02, NFR-PERF-03). It asks about 230 real
   sites for two minutes, and fails when less than 95% of the links have the right type or when
   10% of them take longer than 10 seconds. Look at each link that it calls `WRONG`, and replace
   those that are gone in `tests/fixtures/reference-links.yaml`:

   ```bash
   uv run python scripts/measure_detection.py
   ```

5. Check the runtime dependencies for known vulnerabilities (NFR-SEC-04). Export them with
   their hashes from the lock file, extras included, and audit the list:

   ```bash
   uv export --package maruvan --all-extras --no-dev --no-emit-workspace --format requirements.txt -q -o /tmp/maruvan-requirements.txt
   ```

   ```bash
   uvx pip-audit --requirement /tmp/maruvan-requirements.txt --require-hashes --disable-pip
   ```

   The pages of the interface have npm packages of their own:

   ```bash
   (cd ui && npm audit)
   ```

   Both must report no known vulnerabilities. A vulnerable dependency is updated (then run
   `uv lock` and the license check again) or, when no fix exists, the release notes say
   why it does not affect Maruvan.

6. Run the test requests of the agent skill (FR-AGT-06, AC-18), as
   [`integrations/agent/README.md`](../../integrations/agent/README.md) describes: an agent
   with the skill and the CLI of this release, the local fixtures from `tests/`, a grader
   for `expect` and `global_checks`. The release needs the thresholds of the `acceptance`
   block of `integrations/agent/evals/evals.yaml`. Write the date, the version, the agent
   and the result per case into the pull request.

   Check the Claude Code plugin by hand (AC-20): `claude --plugin-dir
   integrations/agent/plugin` with Maruvan of this release first on `PATH`,
   `/maruvan:archive` on a local fixture from `tests/`, a person answers the server's
   question; the capture must end with a summary and the path of the package. `claude
   plugin validate integrations/agent/plugin` must pass. The marketplace serves the plugin
   of the last release until step 5 of "Publish" moves it to this one.

7. Build the packages into an empty folder:

   ```bash
   rm -rf dist && uv build --all-packages -o dist
   ```

   The folder holds ten files: a wheel and a source archive of each package. Check that
   PyPI will accept the metadata and render the READMEs:

   ```bash
   uvx twine check dist/*
   ```

8. Install the wheels into a clean virtual environment outside the checkout, so that
   nothing is imported from the source tree, and check that the command works:

   ```bash
   uv venv /tmp/maruvan-release
   ```

   ```bash
   uv pip install --python /tmp/maruvan-release dist/*.whl
   ```

   ```bash
   (cd /tmp && /tmp/maruvan-release/bin/maruvan describe --json)
   ```

   `describe` must list every built-in strategy. To check that the extras resolve without
   installing them:

   ```bash
   uv pip install --dry-run --python /tmp/maruvan-release "maruvan[browser,telegram,mcp,view] @ file://$PWD/dist/maruvan-0.1.1-py3-none-any.whl" dist/maruvan_*.whl
   ```

9. Merge the pull request.

## Publish

The owner publishes from the merged commit of `main`, with a token kept outside the
repository, for example in the `UV_PUBLISH_TOKEN` variable of their own shell or in a
keyring. Never put a token in a project file, a script or a commit.

1. Build again from the merged commit, as in step 7, and repeat the check of step 8.
   Write the SBOM of the release in CycloneDX (NFR-SEC-04) outside `dist/`, so that it is
   not uploaded with the packages:

   ```bash
   uv export --package maruvan --all-extras --no-dev --format cyclonedx1.5 --preview-features sbom-export -q -o /tmp/maruvan-0.1.1.cdx.json
   ```

   Build the archive of the agent skill for Claude.ai and the Claude API (FR-AGT-31) the
   same way:

   ```bash
   uv run python scripts/build_skill_archive.py -o /tmp/maruvan-skill-0.1.1.zip
   ```

   After step 3, attach both files to a GitHub release of the tag.

2. Upload the packages in the order of their dependencies, so that every pin can be
   resolved as soon as its package appears:

   ```bash
   uv publish dist/maruvan_schemas-*
   ```

   ```bash
   uv publish dist/maruvan_core-*
   ```

   ```bash
   uv publish dist/maruvan_strategies-*
   ```

   ```bash
   uv publish dist/maruvan_replay-*
   ```

   ```bash
   uv publish dist/maruvan-[0-9]*
   ```

3. Tag the merged commit and push the tag:

   ```bash
   git tag -a v0.1.1 -m "Maruvan 0.1.1"
   ```

   ```bash
   git push origin v0.1.1
   ```

4. Check the release from PyPI on a clean machine or user account:

   ```bash
   uv tool install maruvan
   ```

   ```bash
   maruvan describe --json
   ```

   Check the skill archive of the release on Claude.ai (AC-18, FR-AGT-31): upload it with
   code execution and network access on, and ask to save a small public page. Claude must
   install this version from PyPI in its sandbox, ask before the download and give a file
   to download.

5. Start the next development version, for example `0.2.0.dev0`, in a new pull request
   (step 1 of the preparation). In the same pull request set `ref` in
   `.claude-plugin/marketplace.json` to the new tag, so that the marketplace serves the
   plugin of this release (ADR-0029); `tests/test_claude_plugin.py` checks it. After the
   merge, check that `/plugin install maruvan@maruvan` gets this version.

A published version cannot be replaced. If a release is broken, yank it on PyPI and
publish a fixed version with a new number.
