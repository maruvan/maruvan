---
paths:
  - "packages/maruvan-cli/src/maruvan_cli/mcp/*.py"
  - "packages/maruvan-cli/src/maruvan_cli/parent.py"
  - "tests/test_mcp_*.py"
---

# The MCP server (`maruvan mcp`)

## The tools

`mcp/` is the MCP server `maruvan mcp` (ADR-0028) on the official `mcp` SDK, optional extra
`maruvan[mcp]`: `server.py` has the tools (names of FR-AGT-21/22, documents of the CLI `--json`),
without `from __future__ import annotations` because the run confirmation is an
`Annotated[..., Resolve(closure)]`.

## Captures

`jobs.py` runs captures as `python -m maruvan_cli run --json --progress json` processes and cancels
them with SIGTERM.

A run needs a dry run `plan_id` of the unchanged file and the user's yes through elicitation. The
captures are jobs of origin `mcp` in the catalog: `run_project` queues one through
`RunRequest(queue_for=holder)`, the server claims it by id under the limit shared with
`maruvan worker`, and `job_status`/`list_jobs` read the catalog; over HTTP they live until the
server stops.

## Over HTTP

`http.py` is the local Streamable HTTP transport (`--transport http`): loopback only, a random token
per run in a 0600 file, Host, Origin and token checked by its own ASGI layer, `--print-headers` for
a headers helper.

## Tests

Tests (`tests/test_mcp_server.py`, `tests/test_mcp_jobs.py`) use the SDK client in process, in both
protocol eras, real capture processes against `tests/http_server.py`, and a real
`maruvan mcp --transport http` process on a free port.

## The size of `describe`

A result has to fit in `MAX_RESULT_CHARS`, and every strategy adds 2,000 to 5,000 characters. Therefore `describe` with
`full=true` comes in parts (`_full_description`): as many strategies as fit, `DESCRIBE_SPARE` characters left free, and
`next_cursor` with the number of the next one. Only the first part has the rest of the document. `_drop_titles` takes out the
titles that only repeat the names of options, and `_compact` writes the JSON of all results without spaces: measure a result
with it too. Without arguments `describe` has no option schemas and is about 38,000 characters long.
