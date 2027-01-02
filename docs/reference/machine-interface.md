# Machine interface

[Русская версия](../ru/reference/machine-interface.md)

Maruvan is meant to be driven by scripts, CI jobs and AI agents as much as by people. This
page is the contract they can rely on: JSON output, the event stream, exit codes, the
self-description and the JSON Schemas. Changes to any of them go together with the schemas
and these docs (see [CONTRIBUTING.md](../../CONTRIBUTING.md)).

How to use it in practice: [Automation and AI agents](../guides/automation-and-agents.md).

## Output streams

- **stdout** carries results: with `--json`, exactly one JSON document; without it, the
  result in plain text (a YAML draft, a list of captures, the path of a saved capture).
- **stderr** carries everything meant for a person: progress, warnings, errors, logs. With
  `--progress json` it carries the event stream instead (see [Events](#events)).

So `maruvan run project.yaml --json > result.json` gives a clean JSON file while progress
still shows in the terminal if you ask for it with `--progress text`.

## JSON output

Every command accepts `--json`. The main documents:

| Command | Document |
|---|---|
| `maruvan version --json` | `maruvan`, `project_formats`, `plugin_api`, `python` |
| `maruvan describe --json` | The self-description, schema `describe` (see [describe](#describe)) |
| `maruvan detect URL --json` | Detection result, schema `detection`; a list for several links or `--from-file` |
| `maruvan project new URL --json` | `path`, `text` (the YAML), `strategy`, `candidate`, `problems`, and with `--template` its name in `template` (since 0.5) |
| `maruvan project new --from-file FILE -o DIR --json` | `exit_code`, `created`, `ambiguous` (with the candidates to choose from), `failed` |
| `maruvan project validate PATH --json` | Problems per file: message, field path, line, column, severity |
| `maruvan run FILE\|NAME --json` | `exit_code`, `message`, `capture`, `project_dir`, `manifest` (schema `manifest`), `changes` (since 0.5): how many objects are `new`, `changed`, `gone`, `returned` and `missing` against the [earlier captures](storage-and-environment.md#history-of-a-project), `null` for the first capture and when they could not be compared; `plan` (with `--dry-run`; with `--incremental` also `mode`, `parent_capture_id` and `mode_note`), `problems` |
| `maruvan run DIR --json` | `exit_code` and `runs`: one result of `run FILE` per project, with its `path`. Above the confirmation thresholds without `--yes`: exit code 2 with `message`, `projects`, `estimate`, `plans` |
| `maruvan captures show CAPTURE --json` | The capture manifest, schema `manifest` |
| `maruvan captures diff PROJECT [FROM] [TO] --json` | Since 0.5: `project`, `from`, `to`, `counts`, `kinds`, `total`, `items` (`change`, `kind`, `native_id`, `title`, `before`, `after` and more), `next_cursor`, `screenshots` (since 0.7), `errors`; see [captures diff](cli.md#maruvan-captures-diff) |
| `maruvan captures state PROJECT [CAPTURE\|DAY] --json` | Since 0.5: `project`, `at`, `counts`, `kinds`, `total`, `items` (`state`, `kind`, `native_id`, `title`, `changed_at`, `version` and more), `next_cursor`, `errors`; see [captures state](cli.md#maruvan-captures-state) |
| `maruvan captures timeline PROJECT --json` | Since 0.7: `project`, `captures` (`capture_id`, `started_at`, `checked`, `counts`, `changes`, `kinds`), `errors`; see [captures timeline](cli.md#maruvan-captures-timeline) |
| `maruvan captures history PROJECT OBJECT --json` | Since 0.5: `project`, `object`, `events` (`event`, `capture_id`, `started_at`, `version`, `fields`), `errors`; see [captures history](cli.md#maruvan-captures-history) |
| `maruvan verify TARGET --json` | `valid`, and per capture `path`, `capture_id`, `valid`, `files`, `bytes`, `problems`; with `--due` also `job_id` |
| `maruvan normalize TARGET --json` | `dry_run`, and per capture `capture_id`, `path`, `strategy`, `normalizer`, `status`, `entities`, `added`, `removed`, `changed`, `message` |
| `maruvan project upgrade TARGET --json` | Since 0.5: `exit_code`, `dry_run`, and per file in `files` `path`, `from`, `to`, `changed`, `backup`, `problems`, or `error` |
| `maruvan templates list --json` | Since 0.5: `folder` and `templates` (`name`, `title`, `description`, `for`, `scope`, `project`, `builtin`, `path`, `valid`, `problems`) |
| `maruvan project export NAME --json` | `path`, `name`, `collection`, `id`, and `text` without `--output` |
| `maruvan project import PATH --json` | `storage`, and per file `path`, `valid`, `problems`, `conflict`, `project` |
| `maruvan export TARGET --json` | `path`, `format`, `bytes`, `capture`, `warnings` (personal data warnings) |
| `maruvan view TARGET --json` | One line when the view is ready: `url`, `capture`, `mode` (`replay` or `static`), `opened`, `pid`. The command then runs until SIGINT or SIGTERM |
| `maruvan serve --json` | One line when the server is ready: `url`, `storage`, `opened`, `pid`. The command then runs until SIGINT or SIGTERM. Its API is internal until 1.0 and may change in any version |
| `maruvan search QUERY --json` | `query`, `total`, `results` (`entity_id`, `capture_id`, `kind`, `url`, `title`, `snippet`, `page` and more), `next_cursor`, `index`; with `--facets` (since 0.4) `facets`: per name `total` and `values` (`value`, `count`) |
| `maruvan annotations list --json` | `annotations`: `id`, `target`, `text`, `tags`, `author`, `created_at`, `updated_at`, `in_storage`. The file of `annotations export` follows the schema `annotations` |
| `maruvan reindex --json` | `exit_code`, `search`: `path`, `captures`, `added`, `removed`, `entities`, `busy`, `errors`, `documents` (since 0.4); without `--search-only` also `catalog` and `history` (since 0.5): `projects`, `captures`, `errors` |
| `maruvan tools status --json` | External tools with their status, version and the strategies that use them |

With `--json`, `maruvan run` keeps stderr quiet unless `--progress` or `--debug` is given.

## Events

`maruvan run --progress json` writes one JSON object per line to stderr. Each line follows
the schema `event`. The `job_status` tool of the [MCP server](mcp.md#jobs) returns the
same events; server-sent events of the planned server will use it too.

```json
{"ts": "2026-11-28T10:00:05Z", "event": "progress", "phase": "files", "done": 340, "total": 1240, "bytes": 52428800, "current": "https://example.org/a.pdf", "level": "info", "message": null}
{"ts": "2026-11-28T10:00:06Z", "event": "wait", "seconds": 120, "level": "info", "message": "429 Too Many Requests"}
{"ts": "2026-11-28T11:00:00Z", "event": "finished", "exit_code": 0, "state": "completed"}
```

Common fields: `ts` (UTC time), `event` (type), `level` (`debug`, `info`, `warning`,
`error`), `message`, `project`, `job_id`, and `data` with event-specific details. More fields
may be added; ignore the ones you do not know.

| Event | Meaning | Notable fields |
|---|---|---|
| `progress` | Work advanced. A capture that runs sends one at least every 2 seconds: when its strategy says nothing for that long, the last progress comes again with `data.repeat` (not during a `wait` or the state `waiting`) (FR-STR-17) | `phase`, `done`, `total`, `bytes`, `current` |
| `warning` | Something to look at; the run goes on | `message` |
| `error` | An item or the run failed | `message` |
| `wait` | A pause: `Retry-After`, a lagging wiki database, a reconnect, low memory, a disk below its reserve (then also `state` `waiting`, and `running` when the capture goes on) | `seconds` (required) |
| `blocked` | The source blocks requests or limits them hard. Reserved: the current strategies end such a run with exit code 7 and the class `blocked` or `quota` instead | `message` |
| `awaiting_input` | User input is needed. Reserved for interactive logins | `message` |
| `state` | The job changed state | `state` (required): `queued`, `running`, `paused`, `waiting`, `awaiting_input`, `completed`, `partial`, `failed`, `cancelled` |
| `log` | A log record: `info` milestones, `debug` details. A closed WARC segment comes as a `log` event with `data.warc_segment` (path, size, sha256) | `level`, `message`, `data` |
| `finished` | The run ended. After an error, `data.error_class` names its [class](#classes-of-errors) (since 0.2) | `exit_code` (required), `state` |

### The job log in the package

Every capture keeps the events of its runs in `data/logs/maruvan.jsonl`, one event per
line in the same schema (FR-JOB-10). It has the events from the start of the run, before
the package opened, up to the sealing of the package, so the bag manifests cover it:

- `debug` messages are left out: they come per request;
- `progress` is kept once every 10 seconds per phase, plus the last event of each phase;
- secret URL parameters and URL passwords are masked, the capture folder becomes
  `<capture>` and the home folder `~`, as in the logs of external tools;
- the final `finished` event comes after the sealing and is not in the log; the status is
  in the manifest. A partial capture kept for a resume gets the `error` and `finished`
  events of the stopped run, and the next run appends to the same file.

The manifest lists the file with the role `log`.

## Exit codes

| Code | Name | Meaning | What to do |
|---|---|---|---|
| 0 | `ok` | Success | — |
| 1 | `error` | Runtime error | Read the message; `--debug` shows the traceback. When the connection broke off or timed out and the retries ran out (`error_class` is `network`), a resumable strategy keeps its `.partial` capture once something is saved: run the same command again (for a site that stopped answering, when it answers) to continue it. When a file of the capture cannot be written (`cannot write …`: a full disk, a [path that is too long](storage-and-environment.md#long-paths-on-windows)), do what the message says first |
| 2 | `usage` | A choice is needed or the arguments are invalid, for example several strategies apply without `--strategy` or `--policy` | Choose and run again |
| 3 | `partial` | Partial result: the capture stopped early or is known to miss items, for example a limit was reached; see `coverage` in the manifest. For `maruvan reindex`: some captures could not be read and are not in the search index, the catalog or the history of the project (`errors`). For `maruvan cite --collection`: some projects have no finished capture yet (`missing`) | Inspect. The capture is finished: to get more, raise the limits and run again, which starts a new capture from the beginning. A `web.site.http` crawl with `continue_partial: true` takes what the capture saved instead of downloading it again. For `reindex`, fix or remove the captures listed and run it again |
| 4 | `needs_access` | Authorization or user input is needed: HTTP 401, a login that is refused, a right the source says is missing. Or a required external tool is missing | Add credentials or install the tool (`maruvan tools status`), then run again |
| 5 | `invalid` | Validation failed: a project file, `verify` found a missing, changed or unlisted file, or `captures diff` or `captures state` was given a damaged capture | Fix the file; restore a damaged capture from a copy |
| 6 | `conflict` | The project is already running, the stored copy differs from the external file, the `credentials` are not those of the interrupted capture, an output file exists, another process is changing the search index (`maruvan reindex`), or the storage is being moved | Wait, or use `--force`; for `reindex`, run it again later; for other credentials, put the old ones back or use [`--fresh`](../guides/large-captures.md#stop-and-resume) |
| 7 | `blocked` | The source blocks requests or rate-limits hard: HTTP 403 without a reason, 451 (closed for legal reasons, often by country), 429 after the retries, a bot check. Or the quota of an API is used up. A resumable strategy keeps its `.partial` capture once something is saved; other strategies keep nothing | Wait and run the same command again: a resumable capture continues where it stopped. For 403 and 451, try [a proxy](../guides/websites.md#sites-that-block-your-network) you may use |
| 8 | `unavailable` | The resource is unavailable: deleted, not found, closed or unreachable. Or the storage is not there: its disk is not connected | For the storage: connect the disk and run the same command again. A server that went away in the middle of a capture (`error_class` is `unreachable`) leaves the `.partial` capture of a resumable strategy: run the same command again later to continue it |
| 130 | — | Interrupted with Ctrl+C | Run the same command again to resume |

The list (without 130) is also in `maruvan describe --json` under `exit_codes`. Code
values are defined in `maruvan_core.exitcodes.ExitCode`.

### Classes of errors

A run that ends with an error also names its class, because one exit code covers several
causes (since 0.2, FR-JOB-15). It is `error_class` in the result of
`maruvan run --json`, `data.error_class` in the `finished` event and `error.class` of a job
in `maruvan jobs show --json`:

| Class | Exit code | Meaning |
|---|---|---|
| `usage` | 2 | A choice is needed, or an option is wrong |
| `access` | 4 | A login, a right or a tool is missing |
| `conflict` | 6 | The project runs already, its stored copy differs, or the interrupted capture was begun with other credentials |
| `blocked` | 7 | The source refuses this network or limits its requests |
| `quota` | 7 | The quota of an API key is used up. It comes back with time; a proxy does not help |
| `unavailable` | 8 | The resource is gone, not found or closed |
| `unreachable` | 8 | The source does not answer: DNS, the connection, the certificate |
| `storage` | 8 | The storage is not there |
| `network` | 1 | The connection broke off or timed out, also after the retries |
| `error` | 1 | Anything else |

`error_class` is `null` in the result of a run without an error. More classes may be added;
go by the exit code for the ones you do not know.

## describe

`maruvan describe --json` tells a script or an agent what this installation can do, so it
does not have to guess:

| Key | Contents |
|---|---|
| `schema` | `maruvan.describe/1` |
| `maruvan_version` | Version of Maruvan |
| `project_formats` | Project file versions this release reads: `["1.0", "1.1", "1.2"]` |
| `plugin_api` | Plugin API version |
| `plugin_api_oldest` | The oldest plugin API whose plugins this release loads (FR-PLG-02) |
| `strategies` | Each installed strategy: `id`, `version`, `title` and `description` (`ru`, `en`), `resource_types`, `capabilities`, `experimental`, `requires` and `optional_requires` (`browser`, `tool:NAME`), `options_schema` (JSON Schema of `strategy.options`), `available` with `unavailable_reason` when a required tool is missing on this computer, `plugin` (distribution), `produces` (see below), `plugin_api` (the API it is written for), `permissions` (`network`, `browser`, `docker`, `credentials:KIND`), `adjustable_options` (the options an interrupted capture can be resumed with a new value of) and `distribution` (`name`, `version`, `author`, `license`, `url`) |
| `disabled_plugins` | Plugins left out, with `group`, `name`, `distribution` and `reason`: written for another plugin API, or failing to load (FR-PLG-02) |
| `tools` | External tools: status on this computer, version, license, install hint, `installable` (`maruvan tools install` can install it), for a tool in a container its `image` and the `engine` that runs it, and `used_by` (strategy, required or not); the same data as `maruvan tools status --json` |
| `exit_codes` | `code`, `name`, `meaning` |
| `events` | Event types |
| `defaults` | Network defaults: `robots_policy`, `per_host_rps`, `per_host_connections`, `mask_cookies`, `timeouts`; batch confirmation thresholds |
| `schemas` | Names and `$id` of the JSON Schemas |

`produces` of a strategy says what its captures contain, so a viewer or a script knows how to
read them (a plugin strategy may leave it out):

| Key | Contents |
|---|---|
| `kinds` | Kinds of the normalized entities, such as `["channel", "media", "message"]` |
| `platform` | `platform` of the entities; `null` for the open web |
| `entity_schema` | `$id` of the entity schema |
| `extra_schema` | `$id` of the JSON Schema of `extra`, with one definition per kind in `$defs` |
| `formats` | Raw files whose structure the MIME type does not tell: `pattern` (path under `data/`, `*` also matches `/`), `schema` (format id), `description` |

The manifest of each capture names the same schemas for its files; see
[schemas of the data](../concepts/capture-package.md#schemas-of-the-data).

The human-readable form of the strategies is the [Strategy reference](strategies.md),
generated from the same data.

## JSON Schemas

The formats are JSON Schemas (draft 2020-12) in the `maruvan-schemas` package. They are
contracts: a breaking change gets a new major version and a new file; a minor version only
adds optional fields.

| Name | `$id` | Describes |
|---|---|---|
| `project` | `urn:maruvan:schema:project:1.0` | Project file `project.yaml` — see [Project file](project-file.md) |
| `template` | `urn:maruvan:schema:template:1.0` | What a template of projects says of itself (since 0.5); its other sections follow `project` — see [Templates](project-file.md#templates) |
| `manifest` | `urn:maruvan:schema:manifest:1.0` | Capture manifest `maruvan.json` — see [The capture package](../concepts/capture-package.md) |
| `entity` | `urn:maruvan:schema:entity:1.0` | A normalized entity in `entities.jsonl.gz` |
| `checked` | `urn:maruvan:schema:checked:1.0` | An object that a capture checked and did not save, in `checked.jsonl.gz` (since 0.5); with the state `same`, `capture` names the one that has its content, with `gone` the one that did not find it first |
| `detection` | `urn:maruvan:schema:detection:1.0` | Detection result with candidates and strategy assessments |
| `event` | `urn:maruvan:schema:event:1.0` | One event of `--progress json` |
| `describe` | `urn:maruvan:schema:describe:1.0` | Output of `maruvan describe --json` |
| `extra/<strategy id>` | `urn:maruvan:schema:extra:<strategy id>:1.0` | `extra` of the entities of one built-in strategy: one definition per kind in `$defs` |

The manifest version is 1.2: 1.1 added `schema` and `extra_schema` of artifacts to 1.0, and
1.2 (since 0.5) `mode` and `coverage.checked`. The schema file and its `$id` stay `1.0`, as a minor version only adds optional fields.

Load them from Python by name or by `$id`:

```python
import maruvan_schemas

schema = maruvan_schemas.load("project")
extra = maruvan_schemas.by_id("urn:maruvan:schema:extra:telegram.channel.preview:1.0")
```

The files are in [`schemas/src/maruvan_schemas/json/`](../../schemas/src/maruvan_schemas/json/);
valid examples are in [`tests/fixtures/`](../../tests/fixtures/).
