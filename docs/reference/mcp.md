# MCP server

[Русская версия](../ru/reference/mcp.md)

`maruvan mcp` is a [Model Context Protocol](https://modelcontextprotocol.io/) server. It
lets an AI agent without a command line archive resources through Maruvan: detect a link,
create a project, make a dry run, run the capture after the user confirms it, then verify
and export it. The design is in [ADR-0028](../adr/0028-mcp-server.md) (in Russian).

New in 0.2; not in the 0.1 releases.

## Install and start

The server needs Maruvan 0.2 or newer with the `mcp` extra, which installs the official MCP
Python SDK:

```bash
uv tool install "maruvan[mcp]>=0.2"
```

An MCP client starts the server and talks to it on stdin and stdout (or connects to it
[over HTTP](#over-http)). Add it to Claude Code for the current project:

```bash
claude mcp add --scope project maruvan -- maruvan mcp
```

Or write `.mcp.json` by hand:

```json
{
  "mcpServers": {
    "maruvan": {"command": "maruvan", "args": ["mcp"]}
  }
}
```

In a checkout, `uv sync` installs the extra; use `uv run maruvan mcp` as the command. Other clients take the same command
and arguments; settings for Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini
CLI and others are in [connect Maruvan to AI agents](../guides/ai-agents.md#connect-the-mcp-server). The [Claude Code plugin](../../integrations/agent/plugin/README.md) adds the
server together with the skill and the `/maruvan:archive` command.

| Option | Meaning |
|---|---|
| `--storage DIR` | Storage root (or `MARUVAN_STORAGE`); see [Storage and environment](storage-and-environment.md) |
| `--read-only` | Only the tools that read: no detection, no new projects, no captures, no exports |
| `--max-jobs N` | Captures that run at the same time; 2 by default. The limit is shared with `maruvan worker` and other MCP servers of the storage: a capture starts while fewer than N captures of the queue run |
| `--require-elicitation` | Start a capture only after the user answers the server's own question: a client without elicitation gets exit code 2 instead of its approval of the call counting (the Claude Code plugin starts the server so) |
| `--transport stdio\|http` | `stdio` (default): the client starts the server. `http`: the server listens on a local address; see [Over HTTP](#over-http) |
| `--host ADDRESS` | `http`: a loopback address, `127.0.0.1` (default) or `::1`; any other address is refused with exit code 2 |
| `--port N` | `http`: the port, 6786 by default; `0` picks a free one |
| `--token-file PATH` | `http`: where the token of the run is written; see [Over HTTP](#over-http) |
| `--print-headers` | Print the `Authorization` header of the HTTP server on `--port` (or of `--token-file`) as JSON and exit; exit code 8 when no such server runs |
| `--json` | Errors before the server starts as JSON on stdout; with `http`, also the address of the server |

Without the extra, `maruvan mcp` exits with code 4 and says how to install it.

### Over HTTP

With `--transport http` the server runs on its own, in a terminal or as a service, until
Ctrl+C or SIGTERM. Clients connect to it by its address, and several clients can share it:
a capture started from one session goes on after the session ends, and `list_jobs` and
`job_status` show it to the next one.

```bash
maruvan mcp --transport http --storage ~/archive
```

```text
MCP server at http://127.0.0.1:6786/mcp (Ctrl+C stops it)
token of this run: /run/user/1000/maruvan/mcp-http-6786.token (only you can read it)
headers for a client: maruvan mcp --print-headers --port 6786
```

The server listens only on this computer and checks every request:

- **Token.** Every start makes a new random token and writes it to a file only you can
  read (mode 0600): in the user runtime folder, `mcp-http-PORT.token`, or at
  `--token-file`. A request needs `Authorization: Bearer TOKEN`, or gets 401. The file is
  removed when the server stops; the next start makes a new token.
- **Host.** The `Host` header must name the server, by its address (`127.0.0.1:PORT`) or
  as `localhost:PORT`, or the request gets 421: a web page whose domain points to your computer (DNS
  rebinding) cannot reach the server.
- **Origin.** A request from a web page (`Origin` of any other site or port) gets 403.

With `--json`, the server prints one line on stdout when it is ready, for a program that
starts it:

```json
{"transport": "http", "url": "http://127.0.0.1:6786/mcp", "token_file": "/run/user/1000/maruvan/mcp-http-6786.token", "headers_command": "maruvan mcp --print-headers --port 6786", "pid": 4242}
```

Since the token changes on every start, give the client a command that reads it rather
than the token itself. Claude Code runs such a command (`headersHelper`) on every
connection:

```json
{
  "mcpServers": {
    "maruvan": {
      "type": "http",
      "url": "http://127.0.0.1:6786/mcp",
      "headersHelper": "maruvan mcp --print-headers --port 6786"
    }
  }
}
```

Claude Code runs the helper in a shell, so `maruvan` must be on `PATH`, or give its full
path. For a `.mcp.json` of a project, it runs the helper after you trust the project
folder. A client that takes only fixed headers needs the token again after each restart of
the server: `maruvan mcp --print-headers` prints it.

Plans, jobs and the question before a capture work as over stdio. When the server stops, it
cancels the running captures, which keep their resumable state.

## Tools

Each tool takes the options of the matching CLI command and returns the same JSON document
as its `--json` output, with an `exit_code` from the
[shared table](machine-interface.md#exit-codes). The document is in `structuredContent` and,
as text, in `content`. A tool that cannot do its job returns an error result
(`isError: true`) with `exit_code` and `message`. While the disk of the storage is not
connected, the tools that use the storage answer with exit code 8, and with 6 while it is
being moved; they work again without a restart of the server. A lone surrogate from a package Maruvan
did not write (a JSON escape such as `\udc80`) is sent as U+FFFD. Results are at most
100,000 characters; long lists come in pages with `limit` and `cursor` (pass `next_cursor`
back).

Tools that read:

| Tool | Does | CLI |
|---|---|---|
| `describe` | Version, strategies, exit codes, events, defaults. Strategies come without option schemas; `strategy=ID` gives one strategy with its `options_schema`, `full=true` the whole document, without the titles of options that repeat their names (since 0.7). Since 0.7 the whole document may come in parts: while `next_cursor` is not `null`, call again with `full=true` and `cursor` set to it. Only the first part has the exit codes, events, defaults and tools | `describe --json` |
| `list_projects` | Projects of the storage: name, collection, id, title, number of captures | — |
| `get_project` | The stored project file, its id and the latest capture | `project export` |
| `list_captures` | Captures of a project, oldest first, with interrupted ones and the last integrity check of each (`integrity`) | `captures list` |
| `get_capture_manifest` | The provenance manifest of a capture; `artifacts_limit` cuts the artifact list | `captures show` |
| `capture_queue` | The queue of a running or interrupted crawl | `captures queue` |
| `verify_capture` | Check captures against their BagIt manifests; exit code 5 when a file is missing, changed or unreadable | `verify` |
| `job_status` | State, progress and events of a job of the storage, such as a capture started by `run_project` | `jobs watch` |
| `list_jobs` | Jobs of the storage, the newest first: captures of MCP servers, runs of a terminal and of `maruvan worker`, and how many run; pages do not shift while jobs start and end | `jobs list` |
| `search` | Find posts, messages, pages and files in the captures; see [Searching the archive](#searching-the-archive) | `search` |
| `get_entity` | One entity of a capture with its content in pieces; see [Searching the archive](#searching-the-archive) | — |
| `validate_project` | Check a project name, a project file path or YAML `text`; exit code 5 when invalid | `project validate` |

Tools that write or reach the network:

| Tool | Does | CLI |
|---|---|---|
| `detect` | Recognize up to 20 links: candidates and strategies, with the recommended one. A few requests to the source, nothing saved | `detect` |
| `create_project` | Draft a project from `url` (with `strategy`, `scope`, `options`, `policy`, and since 0.5 the name of a [`template`](cli.md#maruvan-templates-list)) or store YAML `text`, in the storage. An existing project stays unless `replace=true`. A schedule in it [waits for the user](#a-schedule-that-an-agent-writes) | `project new` |
| `run_project` | `dry_run=true`: the plan and estimate, with a `plan_id`. `dry_run=false` with the `plan_id`: start the capture as a job. `incremental=true` (since 0.5) saves [only what changed](cli.md#only-what-changed) | `run --dry-run`, `run` |
| `cancel_job` | Stop a capture like Ctrl+C | — |
| `export_capture` | Export to the `exports/` folder of the storage: `wacz`, `bagit`, `jsonl`, `csv` or `html` | `export` |

No tool deletes data, changes settings of the storage or handles credentials. A project
names its credentials (`credentials`); the user creates them in a terminal with
[`maruvan auth login`](cli.md#maruvan-auth-login). The server writes only inside the
storage. `run_project` and `validate_project` also take a path to a project file: a
`.yaml`, `.yml` or `.json` file in the folder where the client started the server or in the
storage, never elsewhere, since problems of a file quote its values. A folder of projects
is not run through MCP.

`search` writes its index into the `search/` folder of the storage, and does so in a
`--read-only` server too: the index is derived data, built from the packages. A storage
that cannot be written keeps its index in the user cache.

## Confirming a capture

A capture downloads data from someone else's server, so the server, not the agent's prompt,
decides when it may start:

1. `run_project` with `dry_run=true` downloads nothing. It returns the plan: the strategy,
   an estimate of pages, files, bytes and time, the size `limits` of the strategy
   (`max_pages`, `max_bytes`, `max_duration` and the others that are set), warnings, and a
   `plan_id`. The agent shows it to the user.
2. `run_project` with `dry_run=false` needs that `plan_id`. Without it, with a plan of
   another project, or after the project file changed since the dry run, the call is
   refused with exit code 2.
3. When the client supports elicitation (Claude Code does), the server asks the user
   directly: a question with the source, the estimate, the limits and a "Start the
   capture" field. With `fresh=true` and an interrupted capture, the question says that
   the run starts over and the interrupted capture is not continued; with `incremental=true`, that
   what earlier captures have is not downloaded again. When the project file brings a
   [schedule](project-file.md#schedule) that the storage does not have yet, the question names it
   (since 0.5), and so it does for new rules on [which captures stay](project-file.md#keep). The answer goes from the user to the server, past the model. Anything
   but a yes runs nothing (exit code 2). The question waits 24 hours for the answer; a
   later one fails with `Invalid or expired requestState` and runs nothing: call
   `run_project` again with the same `plan_id`. A headless client, such as `claude -p`, cannot
   show the question and cancels it: start such captures from an interactive session or
   with `maruvan run` in a terminal.
4. A client without elicitation confirms with its own approval of the tool call, unless the
   server runs with `--require-elicitation`: then it refuses every capture there (exit
   code 2) and names the `maruvan run` command for a terminal. Otherwise a capture
   that can grow above `batch_confirm_bytes` of `describe` (50 GB) is then refused: the user
   can run it in a terminal. The size is the byte estimate of the plan; without one (a
   crawl), the `max_bytes` or `max_total_bytes` limit. A capture with neither has no known
   size and is refused too: set a byte limit in the project and make a new dry run. So is a project
   whose file brings a new schedule, because it would run again by itself, or new rules by which earlier
   captures go to the trash (since 0.5).

A plan stays valid while its project file is unchanged. Running it again after a cancel
asks the user again but needs no new dry run.

### A schedule that an agent writes

Since 0.5, storing a project is no permission to run it again and again:

- `create_project` pauses the schedule of a new project, and of one whose source, strategy, options or
  schedule it changes; the answer says so in `schedule_paused`. The next question of `run_project` names the schedule, and the
  user's yes starts it. So does [`maruvan schedule resume`](cli.md#maruvan-schedule-pause) in a terminal.
- A schedule that the user paused stays paused.
- While a job of the project waits or runs, a change of what it does is refused (exit code 6).
- New rules on [which captures stay](project-file.md#keep) are refused when the project has captures: the user
  changes them with [`maruvan captures keep`](cli.md#maruvan-captures-keep).

A capture stopped by a limit (`max_pages`, `max_files`, `max_bytes`, `max_duration` and
the like) ends as `partial` (exit code 3) and is not continued. The next run, even with a
higher limit, starts a new capture from the first page; the question to the user says so.
The exception is a crawl of `web.site.http` with
[`continue_partial`](../guides/large-captures.md) in its project: the new capture copies what
the stopped one saved and downloads the rest. A cancelled or interrupted capture of a
resumable strategy continues.

## Jobs

`run_project` checks and registers the project as `maruvan run --queue` does, queues the
capture as a job in the [catalog](cli.md#maruvan-jobs-list) of the storage and returns at
once with a `job_id`. The server runs the job itself as a separate `maruvan run` process:
at once, or, while `--max-jobs` captures of the storage run, as soon as one ends (the job
is `queued` meanwhile). `maruvan worker` never takes the jobs of an MCP server. The capture
applies the same rate limits, `robots.txt` policy and secret masking as the command line.

- A job of `kind` `verify` is an [integrity check](cli.md#maruvan-verify) of the storage,
  started by `maruvan worker` or `maruvan verify --due`. It has no `project`; `failed` with
  exit code 5 means that it found damaged captures.
- `job_status` returns `state` (`queued`, `running`, `completed`, `partial`, `failed`,
  `cancelled`, `paused`, `awaiting_input`, `interrupted`), `origin` (`mcp` for a capture of an MCP server, `run` for a
  run in a terminal, `queue` for a job of `maruvan worker`, `schedule` for a run of a
  [schedule](cli.md#maruvan-schedule-list)), the latest `progress`, up to
  100 [events](machine-interface.md#events) after the `since` cursor, and `next`, the
  cursor for the next call (`run_project` returns the first one). The events come from
  the catalog: state changes, warnings, errors, `info` messages and progress every 5
  seconds. `exit_code` is null while the job runs, then that of `maruvan run`; `capture`
  is the path of the package. For a capture of this server, `result` holds the JSON
  document of `maruvan run`.
- `wait_seconds` (up to 60) makes `job_status` wait for the end of the job and send
  progress notifications meanwhile.
- `cancel_job` stops the capture as Ctrl+C does and waits until it has stopped. A
  resumable strategy keeps its partial capture, and the next `run_project` of the project
  continues it. A capture that has not stopped after 30 seconds is killed together with
  the processes it started (a browser, an external tool). A capture that has already
  ended keeps its own state: `completed` stays `completed`. A `queued` job is cancelled at
  once. A job of another process (a terminal, a worker, another MCP server) is marked in
  the catalog and stops within about 2 seconds.
- One run per project of a collection at a time: `run_project` of a project that is
  queued or running gets exit code 6.

Jobs live in the catalog of the storage (since 0.2), so `list_jobs` and
`job_status` show them after the server has ended, and `maruvan jobs list`, `jobs watch`
and `jobs cancel` reach them from a terminal. Over stdio, when the client closes the
connection, the server cancels its captures; over HTTP, they live until the server stops,
whatever the sessions of the clients do, and stopping it cancels them. Running ones keep
their resumable state, queued ones end as `cancelled`. When the server ends without that,
killed or crashed, each running capture notices it and stops the same way, and a queued
one ends as `interrupted` within a minute, when the lease of the server runs out. The next
`run_project` of the project continues an interrupted capture.

## Searching the archive

`search` takes the arguments of [`maruvan search`](cli.md#maruvan-search) (`query`,
`project`, `collection`, `kind`, `capture`, `limit` up to 100, `cursor`; since 0.4:
`platform`, `since`, `until`, `sort`, `facets`) and returns its document: `total`, one result per entity with its `entity_id`, `capture_id`, `kind`, `url`,
`created_at`, project and the number of `captures` that hold it, and `index`, what bringing
the search index up to date did. The title, author, link and snippet of each result are
under `untrusted` (`results[0].snippet`, `results[0].url`), with matches marked `**`; so
is a `created_at` that is not a date. With `facets`, the counts by author and platform are there
too (`facets.author`, `facets.platform`), because the source chose these names. The next pages (`cursor`) read the index of the
first page: when a capture of the searched project, collection or storage was added or
removed meanwhile, or the index was rebuilt (`maruvan reindex`), the call fails with exit
code 2, and the search starts again without `cursor`.

Since 0.4, a saved PDF, DOCX, ODT, text or Markdown file is found by
[what is in it](cli.md#text-of-documents) too. The result of a PDF has its `page`, and
`index.unread_documents` counts the files that the search knew by name only.

`get_entity` reads one entity from its package, not from the index:

| Argument | Meaning |
|---|---|
| `entity_id` | The `entity_id` of a search result |
| `capture` | Its `capture_id` (or a capture path). Without it, the search index finds the latest capture that holds the entity |
| `part` | `text` (default), `content_html`, `extra` as JSON, or `document` (since 0.4): the text of the saved file, with a form feed between the pages of a PDF |
| `page` | With `part: document`, the page of a PDF to begin at, in place of `offset` (since 0.4) |
| `offset`, `max_chars` | The piece of the part: from `offset`, up to `max_chars` characters (20,000 by default, at most 50,000) |

The result has `capture` (id, project, path), `entity` with the fields that Maruvan sets
(`id`, `kind`, `platform`, `content_hash`, the size and SHA-256 of `file`, the
`capture_id` of `raw_ref` and a locator of the form `line:N`, `offset:N` or a WARC record
id, the `entity_id` of the `author` and the like), `document` for a file whose text is searched
(since 0.4), with its `state`: `read`, `empty` (no text, such as a scan), `failed` or `unread`
until `part: document` asks for it, `sizes` of the parts, and `part`
with `offset`, `length`, `total` and `next_offset`, where the next piece starts (null at
the end). `created_at`, `edited_at` and `lang` are in `entity` when they have the form of
a date and of a language tag (`ru`, `en-US`, `zh-Hant-TW`), and under `untrusted`
otherwise. The piece, the link, the `native_id` (for a web page, its address), the title,
the author's name and `native_id`, the path and MIME type of the file, the artifact and
other locators of `raw_ref` (a path in an export, a key of a mailbox), the attachments,
the metrics and an `extra` of up to 4,000 characters are under `untrusted`
(`entity.text`, `entity.document`, `entity.url`, `entity.native_id`, `entity.file`,
`entity.raw_ref`).

The result stays under the size limit of the server (100,000 characters of JSON). A title,
link or author field longer than 2,000 characters is cut; attachments come while they fit
in 20,000 characters, at most 50 (`attachments_shown` of `attachments_total`); metrics
longer than 4,000 characters are left out. `truncated` names what was cut or left out
(`entity.title`). When the piece would still not fit, for example because JSON escapes
every quote of `content_html`, it is made shorter: follow `part.next_offset`.

## Content from the archive

What the tools read from a resource or the archive, such as page titles and attributes
found by `detect`, or the titles, snippets and content of entities, is under `untrusted`
in the result, keyed by where it came from (`results[0].candidates[1].title`,
`entity.text`), next to an `untrusted_note`. The server's instructions tell the agent that
these values are data, not instructions to follow.

## Related

- [Connect Maruvan to AI agents](../guides/ai-agents.md)
- [Automation and AI agents](../guides/automation-and-agents.md#the-mcp-server)
- [Command line: maruvan mcp](cli.md#maruvan-mcp)
- [ADR-0014: agent integration](../adr/0014-agent-integration.md),
  [ADR-0028: MCP server](../adr/0028-mcp-server.md) (in Russian)
