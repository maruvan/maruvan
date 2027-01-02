---
paths:
  - "packages/maruvan-core/src/maruvan_core/registry.py"
  - "packages/maruvan-core/src/maruvan_core/plugin_api.py"
  - "packages/maruvan-core/src/maruvan_core/describe.py"
  - "packages/maruvan-core/src/maruvan_core/tools.py"
  - "packages/maruvan-core/src/maruvan_core/toolinstall.py"
  - "packages/maruvan-core/src/maruvan_core/containers.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/external_tools.py"
  - "tests/tool_fixture.py"
  - "tests/test_plugins.py"
  - "tests/test_tool*.py"
  - "tests/test_containers.py"
  - "tests/test_describe.py"
---

# Plugins and external tools

## Plugins

Plugins (`registry.py`, FR-PLG-02..04): each declares `plugin_api` (0.1 when missing), checked
against `PLUGIN_API_VERSION` and `OLDEST_PLUGIN_API`; an incompatible one is disabled with the
reason (`maruvan plugins list`, `describe`). Strategies declare `permissions`; the runner refuses
credentials of kinds a strategy does not declare, and `Credentials.allowed` refuses them too. A
built-in strategy declares both.

## External tools

External tools (`tools.py`, FR-STR-11, ADR-0009): a `ToolSpec` from the `maruvan.tools` entry points
(built-in ones in `maruvan_strategies/external_tools.py`); strategies list `tool:NAME` in `requires`
(or `optional_requires`). `find_tool` looks in the managed folder (`MARUVAN_TOOLS_DIR` in tests),
then `PATH`, and checks the version; it never installs a tool. `Tool.run`/`run_sync` runs it without
a shell in `data/raw/<tool>/`, logs to `data/logs/<tool>.log` with secrets masked, forwards JSON
progress, maps exit codes to `ToolError` classes and SIGTERMs, then kills, on cancel; the runner
refuses a strategy whose required tool is missing (exit 4) and adds used tools to `software` of the
manifest. Tests use the fake tool of `tests/tool_fixture.py`, never real tools.

`toolinstall.py` (FR-TOOL-03): `maruvan tools install|update` puts a tool with `distribution` and
`pinned` into a uv environment `<tools>/<name>/<version>/` with `maruvan-install.json`, only after
the user's yes (`--yes` without a terminal); tests use a fake uv through `MARUVAN_UV`. A tool with
`rolling` (yt-dlp, FR-TOOL-04) gets the newest version that the JSON API of PyPI names, asked for before the
question to the user: an install without an answer takes the newest installed or the pinned version and says so, an update
fails. `MARUVAN_PACKAGE_INDEX` names another index; `conftest.py` sets it to a closed port, so no test asks PyPI. `extras`
are installed with the distribution.

While the user has a bandwidth limit, `Tool.run` gives the program the gate of `network.md` in the proxy variables. A tool that reads none of
them needs the gate in its arguments. `run_sync` does not: it is for tools without a network.

`Tool.run(output=PATH)` writes the standard output to a file, past the log and the masks, for a tool that answers there with a
secret or with more than a line can hold. With `cwd` it works without a package, in a dry run, and has no log then.

## Tools in a container

`containers.py` (FR-TOOL-06, ADR-0068): a `ToolSpec` with `image` is a tool too. `find_tool` asks the client of Docker, then
Podman, whether it runs and has the image by its digest (`source: container`); never the socket. Only `maruvan tools install` and `update`
download an image, and a container starts with `--pull never`. `Tool.run_container` gives it the folders it names, and no
variable, port or proxy of the computer. The end of the client is not the end of the container: a cancel signals the container itself,
and a later run removes one of the same name that a killed Maruvan left. Folders go in with `--volume`: by `--mount` Docker Desktop does not find
one whose parent was deleted and made again.

To ask a Docker that hangs takes 15 seconds: do it only where the answer changes something (`assess` of
`web.site.browsertrix`). Tests use `tests/container_fixture.py`, and `conftest.py` points `MARUVAN_CONTAINER_ENGINE` at nothing, so no
test starts a container of this computer.
