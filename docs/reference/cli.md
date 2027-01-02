# Command line

[Русская версия](../ru/reference/cli.md)

The `maruvan` command is the main interface of Maruvan. This page lists every
command and option of the current version. `maruvan COMMAND --help` prints the
same from the installed version.

Rules that hold for every command:

- `--json` prints one machine-readable JSON document to stdout. Without it, results go to
  stdout and human messages (progress, warnings, errors) to stderr.
- Exit codes are stable: see [Machine interface](machine-interface.md#exit-codes).
- `--storage DIR` (or `MARUVAN_STORAGE`, or the setting of
  [`maruvan storage use`](#maruvan-storage-use)) selects the storage root where a command
  reads or writes captures: see [Storage and environment](storage-and-environment.md).

## Global options

These go before the command (`maruvan -v run …`); `maruvan run` also accepts them after
the command.

| Option | Meaning |
|---|---|
| `-v`, `--verbose` | Show every saved URL and other details |
| `-q`, `--quiet` | Show only errors |
| `--debug` | Show HTTP requests, debug logs and tracebacks |
| `--install-completion` | Install shell completion for the current shell |
| `--show-completion` | Print the completion script |
| `--help` | Show help and exit |

## maruvan version

Show the version of Maruvan, the project formats it reads, the plugin API version and the
Python version.

```bash
maruvan version --json
```

| Option | Meaning |
|---|---|
| `--json` | Machine-readable output |

## maruvan describe

Describe this installation for AI agents and scripts: installed strategies with their
option schemas, project formats, exit codes, event types, network defaults and JSON
Schemas. Without `--json` it lists the strategies.

```bash
maruvan describe --json
```

| Option | Meaning |
|---|---|
| `--json` | The full description (schema `describe`); see [Machine interface](machine-interface.md#describe) |

## maruvan detect

Recognize what is behind links: resource candidates and the strategies that can save each
of them, with the recommended one marked.

```bash
maruvan detect https://example.org/ @example_channel
maruvan detect --from-file links.txt --json
```

| Argument or option | Meaning |
|---|---|
| `URLS…` | Links, plain domains or `@telegram_names` |
| `--from-file FILE` | A list of links: see [Lists of links](#lists-of-links) |
| `--concurrency N` | Links detected at the same time (default 8) |
| `--per-host N` | Links of one host detected at the same time (default 2) |
| `--no-tls-verify` | If a site's certificate fails the check, detect it again without the check; see [Sites with a broken certificate](#sites-with-a-broken-certificate) |
| `--proxy URL` | Detect through this proxy: `http://`, `https://` or `socks5://HOST:PORT`; see [Through a proxy](#through-a-proxy) |
| `--json` | The detection result (schema `detection`); a list when several links or `--from-file` are given. A link that cannot be checked gives `input` and `error` instead |

The strategies of a candidate are ordered by their score, the best one first and
recommended; [how the score is made](../concepts/how-it-works.md#strategies-and-the-recommendation).
In the JSON each has its `rating`, `pros`, `cons`, `warnings` and, when detection knows
enough, an `estimate` with `requests` and `duration_s`. The texts are in the language of the
locale, named in `language`: `ru` or `en`, and `hy`, `fr` or `de` (since 0.4).

The first candidate is what the link is. Since 0.7 the home page of a site is the site, also
when it leads to a page below, such as `/en/`; so is the address of a blog or a wiki in a
folder of its site. Any other address is a page, and its site is the second candidate.

Detection makes a small, bounded number of requests per link: at most 20 in 15 seconds. A slow
site has longer for its first answer, as long as `network.timeouts` gives a capture. Detection
is as polite as a capture:

- Requests to one host keep its rate: the first 4 go at once, then 2 a second
  (`per_host_rps`). Several links are detected in parallel, within both limits, and the
  links of one host share its rate.
- A host that answers 429 or 503 with `Retry-After` is not asked again before that time.
  Detection does not wait longer than 2 seconds: the link gets availability `blocked`, and
  so do the next links of that host.

A link that redirects is matched again at the address it leads to, and `final_url` shows
that address: a short link to `t.me` is detected as a Telegram channel. Candidates that
several detectors find are one candidate with the evidence of all of them. The command
exits with code 2 if a link cannot be checked.

### Sites with a broken certificate

Detection checks the TLS certificate of every site. A certificate that fails the check —
expired, self-signed, issued for another name or by an unknown CA — gives availability
`tls_error`, and `tls_problem` says why in the words of OpenSSL, such as
`certificate has expired`. Old sites that nobody maintains any more often look like this.

To save such a site anyway, pass `--no-tls-verify` to `detect` and `project new`. A site
whose certificate passes the check is still checked. For a site that fails it, detection
starts again without the check: the result has `"tls_verify": false`, and `project new`
writes `network.tls_verify: false` into its project with a comment that says why. Validation
and every run then warn, and the manifest records `tls_verify: false`: the capture cannot
prove that it came from the real site. For a site of a private CA, set
`network.ca_bundle` instead.

A connection that breaks off, also inside the TLS handshake, says nothing about the
certificate. Detection asks once more; if the site drops that connection too, the
availability is `unreachable` and the result has `"connection_lost": true` (since 0.4.1). This is
often temporary: run the command again. `--no-tls-verify` changes nothing there. `tls_error`
without `tls_problem` means that TLS failed for another reason, such as a site that supports
only old versions of it; the flag does not help there either.

```bash
maruvan detect old.example.org --no-tls-verify
maruvan project new old.example.org --no-tls-verify --policy recommended -o old-site/project.yaml
```

### Through a proxy

A site that blocks your network, or answers only in some countries, gives availability
`blocked` or `unreachable`. Detect it through a proxy with `--proxy`: HTTP, HTTPS and
SOCKS5 proxies work (`socks5h://` resolves host names at the proxy). The result has
`"proxy": "configured"`; the proxy URL is not shown, as it may hold a password.

`project new --proxy` writes the proxy into `network.proxy`, so the capture goes the same
way. A proxy URL with a password is not written into the file: the project gets
`proxy: ${MARUVAN_PROXY}` with a comment, and you set `MARUVAN_PROXY` to the URL before
`maruvan run`.

```bash
maruvan detect example.org --proxy socks5://127.0.0.1:1080
maruvan project new example.org --proxy socks5://127.0.0.1:1080 --policy recommended -o example/project.yaml
```

Without `--proxy`, detection uses the standard proxy variables (`HTTPS_PROXY` and others),
like any HTTP request of Maruvan. A project without `strategy.id` is detected at its first
run with its own `network` settings: proxy, User-Agent, CA bundle, headers, host
overrides, bind address and per-host rate.

### Lists of links

`--from-file` of `detect` and `project new` reads three formats:

| Format | How it is recognized | Content |
|---|---|---|
| TXT | Any other file | One link per line. Empty lines and lines starting with `#` are skipped, and so is the rest of a line after ` #` |
| CSV | `.csv` | A header row with a `url` column, and optional `name` and `title` columns. Commas, semicolons and tabs work as separators |
| HTML | `.html`, `.htm`, or a file starting with the bookmarks header | Browser bookmarks: every `http`, `https` and `ftp` link; the link text is the title |

A link that appears twice is kept once; links that differ only in tracking parameters such
as `utm_source`, or in an anchor such as `#team`, count as the same link. `/#/about` and `/#/news` are two
pages, so they are two links.

## maruvan project new

Create a project file from a link: detect the resource, choose a strategy and draft
`project.yaml`.

```bash
maruvan project new https://example.org/ --policy recommended --name example-org -o project.yaml
maruvan project new --from-file links.csv --policy recommended -o projects/
```

| Argument or option | Meaning |
|---|---|
| `URL` | Link to the resource |
| `--from-file FILE` | Create one project file per link of a [list](#lists-of-links) in the folder `-o DIR` (see below) |
| `--name NAME` | Machine name of the project (lowercase Latin letters, digits, hyphens); by default made from the title or the host |
| `--title TEXT` | Title; by default from detection |
| `--description TEXT` | Description; by default a draft to refine |
| `--collection NAME` | Collection of the project |
| `--strategy ID` | Use this strategy |
| `--template NAME` | Since 0.5: fill in the sections of a [template](#maruvan-templates-list), such as `telegram-daily`, or of a file with one. Your own `--set`, `--collection` and `--scope` win |
| `--scope SCOPE` | Pick the candidate with this scope, such as `site` or `page`. `page` is what the address itself shows, a page, a file or a post, never the site or the channel around it: the home page of a site is saved as one page. `section` (since 0.6) is a page of a website and the pages under it: see [one section of a site](../guides/websites.md#one-section-of-a-site) |
| `--set KEY=VALUE` | A strategy option; repeat for several. Values are parsed as YAML: `--set max_pages=200`, `--set 'skip_types=[video]'` |
| `--policy POLICY` | When several strategies apply: `recommended` takes the recommended one; `warc-only` takes a plain web capture (a `web.*` strategy, or `file.http` with `payload_policy: warc-only`); `ask`, like no policy, asks in a terminal and stops with the list elsewhere; see [Choosing in the terminal](#choosing-in-the-terminal) |
| `-o`, `--output FILE` | Write the file here, creating missing folders; without it the YAML goes to stdout. With `--from-file`, the folder for the project files |
| `--force` | Overwrite the output file |
| `--no-tls-verify` | If the site's certificate fails the check, detect it without the check and write `network.tls_verify: false` into the project; see [Sites with a broken certificate](#sites-with-a-broken-certificate) |
| `--proxy URL` | Detect through this proxy and write it into `network.proxy`; a URL with a password is written as `${MARUVAN_PROXY}`. See [Through a proxy](#through-a-proxy) |
| `--json` | Print the path, the text, the strategy, the chosen candidate and problems |

When several strategies apply and neither `--strategy` nor `--policy` is given, the command
asks in a terminal, as below. Elsewhere it lists them and exits with code 2. Since 0.6 this is so for
every website, because it can be crawled over HTTP or in a browser: give a script one of the two flags. An existing
output file without `--force` is exit code 6.

### Choosing in the terminal

When stdin and stderr are a terminal, `project new` shows the strategies as a choice card
on stderr: the resource and its size, then each strategy with its pros (`+`), cons (`-`),
warnings (`!`), needs and estimate, the recommended one first. The time is
[rough](../concepts/how-it-works.md#strategies-and-the-recommendation). Titles, pros, cons
and most warnings are in Russian when the locale is Russian, else in English. Answer with a
number or a strategy id; Enter takes the recommended one, and `q` chooses none (exit code 2,
as without a terminal).

```text
Detected: website.wordpress (site), Example Blog
  https://example.org/ · posts 1240 · pages 80 · media 3391

  1. cms.wordpress.api: WordPress through the REST API (recommended)
     + All posts, pages, comments and media as JSON data, without the duplicates of date and tag archives
     + Faster than a web copy: a hundred records per request
     - The look of the pages is not saved: a web copy (web.site.http) does that
     needs: tool:wparc
     estimate: requests 3441, time 28m41s
  2. web.site.http: Website copy (HTTP crawl)
     + The site looks like the original and opens in a web archive viewer
     - Does not run JavaScript: what a script builds is not saved
     - A strategy through the API may fit this platform better
     - Archives, tags and service pages repeat the content: expect more requests than estimated
     estimate: pages 1320, requests 4711, time 39m16s
Choose a strategy, 1-2 or q to choose none [1]:
```

The command never asks with `--json`, `--strategy` or `--policy recommended|warc-only`,
or without a terminal: scripts and agents get exit code 2 and the list, as before
(FR-CLI-02). `maruvan run` of a project without `strategy.id` does not ask either: pass
`--policy`, or set `strategy.id` in the project. A project that was saved before goes on with the
strategy of its last run, as long as its `target` is the same.

### Projects from a list of links

With `--from-file`, the command detects the links of the list in parallel, as
`detect --from-file` does, and writes `DIR/<name>.yaml` for every link that has one strategy
to use. `--name`, `--title`, `--description`, `--strategy` and `--set` do not go with it, `--template` does.

- The name comes from the `name` column of a CSV list, or from the title or the link. A
  name used twice gets `-2`, `-3`.
- A link with several strategies gets no file unless `--policy` picks one. In a terminal,
  the command shows the card of each such link and asks; `s` skips the link. The result
  lists the links left under `ambiguous` with their candidates, so you can choose and
  create them with `maruvan project new URL --strategy ID`.
- A link that cannot be detected, or whose file exists without `--force`, is listed under
  `failed`.
- With `--scope page`, every link is saved as what is at its address, for example for the
  [sources of a text](../guides/automation-and-agents.md#save-the-sources-of-a-text). A link
  to a whole channel or folder is then listed under `failed`.

With `--json`, the result is `exit_code`, `created` (`input`, `line`, `path`, `name`,
`title`, `url`, `scope`, `strategy`, `problems`), `ambiguous` (`input`, `line`, `normalized_url`, `message`,
`candidates`) and `failed` (`input`, `line`, `error`, `exit_code`). The exit code is 0
when every link got a valid file. Otherwise it is the code all problems share: 2 for a
choice or a bad link, 5 for an invalid file, 6 for an existing file, 7 or 8 for a blocked
or unavailable resource. Problems with different codes give 1. Run the folder with
`maruvan run DIR`.

## maruvan project validate

Check project files against the project format and the options schema of their strategy.
Each problem names the file, the line and the field.

```bash
maruvan project validate project.yaml campaigns/
```

| Argument or option | Meaning |
|---|---|
| `PATHS…` | Project files, or folders that contain project files |
| `--json` | Problems as JSON |

Exit code 5 means at least one file is invalid.

## maruvan project export

Print or write the stored project file of a registered project, with its `id`, to move the
project to another storage or machine. Captures are not copied.

```bash
maruvan project export example-org -o example-org.yaml
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Project name |
| `-o`, `--output FILE` | Write the file here; without it, print the file to stdout |
| `--force` | Overwrite an existing output file |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `path`, `name`, `collection`, `id`, and `text` when there is no `--output` |

An existing output file without `--force` is exit code 6.

## maruvan project import

Add project files to the storage, keeping their `id`. On the other machine,
`maruvan run` of the same file then adds a new capture to the same project. Captures are not
copied: [`maruvan import`](#maruvan-import) brings those.

```bash
maruvan project import example-org.yaml --storage /mnt/archive
```

| Argument or option | Meaning |
|---|---|
| `PATHS…` | Project files, or folders that contain project files |
| `--force` | Replace a stored copy that was changed since its last run |
| `--storage DIR` | Storage root |
| `--json` | `storage` and one entry per file: `path`, `valid`, `problems`, `conflict`, `project` |

Every file is validated first, and an invalid file is not added (exit code 5). A project
with the same name and another `id`, or a stored copy changed since its last run, is a
conflict (exit code 6). A path that does not exist is exit code 2.

## maruvan run

Run a project: save the resource into a new capture package.

```bash
maruvan run project.yaml
maruvan run projects/ --yes
maruvan run example-org
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | A project file; a folder, to run every project file in it (`.yaml`, `.yml`, `.json`, also in subfolders, hidden ones skipped) one after another; or the name of a registered project, to run its stored copy |
| `--storage DIR` | Storage root (env `MARUVAN_STORAGE`) |
| `--collection NAME` | Collection of a project given by name, when the name is not unique |
| `--output DIR` | Write the package to this folder instead of the storage; needs `--no-register` |
| `--no-register` | Do not add the project to the storage |
| `--dry-run` | Print the plan and the estimate as JSON; download nothing. `estimate.seconds` is a lower bound: the requests (or pages, or files) at `network.per_host_rps`, without transfer time, or the size at the [bandwidth limit](../guides/large-captures.md#leave-some-of-the-line-free) when that takes longer; `null` when the strategy cannot count them. `limits` lists the size limits set in the options (`max_pages`, `max_files`, `max_messages`, `max_entries`, `max_bytes`, `max_total_bytes`, `max_duration`, `max_file_bytes`, `max_media_bytes`); a capture stopped by one is `partial` and is not continued |
| `--yes` | Run a folder above the confirmation thresholds without asking (see below) |
| `--force` | Replace the stored copy of the project even if it was changed since the last run |
| `--fresh` | Start a new capture instead of resuming an interrupted one |
| `--incremental`, `--full` | Save only what is new or changed since the last capture, or everything (the default). New in 0.5, see [below](#only-what-changed) |
| `--progress text\|json\|none` | Events on stderr: `text` (the default; `none` with `--json`), `json` lines or nothing |
| `--policy recommended` | When the project has no `strategy.id` and several strategies apply, take the recommended one |
| `--queue` | Download nothing: check and register the project, then add it to the queue that [`maruvan worker`](#maruvan-worker) runs. Not with `--dry-run`, `--no-register` or `--output` |
| `--priority N` | With `--queue`: higher runs first, from -100 to 100 (default 0) |
| `-v`, `-q`, `--debug` | Output detail, as the global options |
| `--json` | Print the result: exit code, message, [`error_class`](machine-interface.md#classes-of-errors), capture path, project folder, manifest, `changes` (since 0.5), plan, problems. For a folder: `exit_code` and `runs`, one such result per project with its `path` |

What `run` does:

1. Validates the project file and substitutes `${VAR}` values from the environment.
2. Registers the project in the storage, or updates its stored copy. If the stored copy was
   changed elsewhere since the last run, it stops with exit code 6 unless `--force` is
   given.
3. Chooses a strategy by detection if the project has no `strategy.id`, and writes the
   choice into the stored copy.
4. Resumes an interrupted capture of the project if there is one, or starts a new one.
5. Writes the package to a `.partial` folder and renames it when done.
6. Records the run as a job in the catalog of the storage, `maruvan.db` (since 0.2):
   its state, events and capture, see [`maruvan jobs`](#maruvan-jobs-list).
   With `--progress json` the events carry its `job_id`. A catalog that cannot be written is
   a warning; the capture goes on without it. Dry runs and runs with `--no-register` are not
   jobs.
7. Compares the capture with the earlier ones of the project (since 0.5) and prints, for example,
   `since the last capture: 12 new, 3 changed`; with `--json` it is `changes`.
   [`maruvan captures diff`](#maruvan-captures-diff) lists these objects. What counts as a
   change is in the [history of a project](storage-and-environment.md#history-of-a-project). The
   capture and its job are finished by then: a comparison that fails or is stopped with Ctrl+C is
   only a warning, and the next run does the work.

With `--queue`, steps 1 to 3 run as above, so a wrong project, a missing tool or a choice
of strategy is reported at once, and a folder above the thresholds still needs `--yes`.
Then the job is added to the queue (since 0.2) and the command prints
`queued: JOB_ID`; with `--json` the result has `job_id` and no capture. A project waits in
the queue once: a second `--queue` while its job waits exits with code 6. The worker runs
the same file later, or the stored copy for a project given by name.

Exit codes: 0 complete (with `--queue`: queued); 3 partial (the capture stopped early, for
example at a limit; see `coverage` in the manifest); 4 a required external tool is missing; 5 invalid project;
6 conflict or the project is already running; 7 blocked by the source; 8 the resource or the
[storage](storage-and-environment.md#when-the-storage-is-not-there) is not available; 130
interrupted with Ctrl+C. Run the same command again to resume after 7 or 130, after 8 when
the disk of the storage was away or the server went away in the middle, and after 1 when the
connection broke off or timed out (`error_class` is `network`): a strategy with the
`resumable` capability continues its capture, the others start over.

The first `run`, `import` or `project import` in a terminal asks where to keep the storage
(since 0.2). Enter takes the usual folder. Nothing asks when a storage is
there or chosen, without a terminal, or with `--json`, `--yes` or `--dry-run`.

### Running a folder

The projects of a folder run one after another, in name order. The exit code is 0 when
all of them pass; the code they share when every failed project failed with the same code;
otherwise 1.

Before a folder runs, the command checks two thresholds from `maruvan describe`
(`defaults`): `batch_confirm_projects` (20 projects) and `batch_confirm_bytes` (50 GiB).
With more projects, or when the summed estimate of their dry runs is bigger, the command
asks for confirmation at a terminal. Without a terminal, or with `--json`, it stops with
exit code 2 before anything runs (FR-AGT-08) and prints `message`, `projects`, `estimate`
(`projects`, `bytes`, and `unknown`: files without a size estimate) and `plans`. Check the
estimate, then run again with `--yes`. `--yes` also skips the dry runs. Projects without a
size estimate, such as most websites, do not count towards the bytes.

`--dry-run` on a folder prints one plan per project in `runs` and never asks.

### Only what changed

New in 0.5 (FR-VER-02). `--incremental` does not download again what an earlier capture of the project
has:

```bash
maruvan run example-files --incremental
```

- Strategies with the capability `incremental` do this: `web.site.http`
  ([how it works](../guides/websites.md#only-what-changed)), the `wiki.*` strategies
  ([how each tells that a page did not change](../guides/wikis.md#only-what-changed)), `cms.wordpress.*`
  ([what it saves again](../guides/websites.md#save-only-what-changed-on-the-blog)), `feed.rss`
  ([when a file counts as the same](../guides/feeds.md#save-the-feed-again)), and `storage.ftp`,
  `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public` and `cloud.gdrive.public`
  ([how each tells that a file did not change](../guides/files-and-storage.md#only-what-changed)).
  `telegram.channel.mtproto` has its own option `incremental` in the project instead.
- The run makes a full capture when there is nothing whole to go on from, and warns why: another
  strategy, login or address in the last capture, a capture that is damaged or not here, or a strategy
  that saves everything every time. The first capture is always full.
- An interrupted capture is continued in the mode it was started in.
- `mode` and `parent_capture_id` in the manifest say what a capture is, and `stats.unchanged` how many
  objects did not change. `--dry-run` gives `mode`, `parent_capture_id` and `mode_note`; its estimate
  counts everything.

Such a capture needs the ones before it, back to the last full one: see
[incremental captures](../concepts/capture-package.md#incremental-captures).

## maruvan jobs list

List the jobs of the storage, the newest first. New in 0.2
([ADR-0032](../adr/0032-catalog-and-jobs.md), in Russian). Every `maruvan run` that
registers its project is a job, also the captures started by the [MCP server](mcp.md),
under the same `job_id` as there: the server queues them in the catalog and runs them
itself. A check of [`maruvan verify --due`](#maruvan-verify) is a job of kind `verify`
without a project, shown as `(integrity check)`; exit code 5 means it found damage.

```bash
maruvan jobs list
maruvan jobs list --state running --json
```

| Option | Meaning |
|---|---|
| `--state STATE` | Only jobs in this state; repeat for several: `queued`, `running`, `completed`, `partial`, `failed`, `cancelled`, `paused`, `awaiting_input`, `interrupted` |
| `--project NAME` | Only jobs of this project, by name or `prj_` id |
| `--limit N` | At most N jobs (default 50) |
| `--storage DIR` | Storage root |
| `--json` | `catalog` (the path of `maruvan.db`) and `jobs`: `job_id`, `kind`, `origin` (`run` for a direct run, `queue` for a queued one, `schedule` for one of a [schedule](#maruvan-schedule-list), `mcp` for a capture of an MCP server), `state`, `project`, `project_id`, `collection`, `priority`, `attempts`, `exit_code`, `message`, `error` (its `class` and `message`), `capture_id`, `options` (what the worker passes to `maruvan run`), `progress`, `lease_owner`, `lease_expires_at`, `cancel_requested_at`, `not_before` and `not_after` (when a queued job may start), `created_at`, `started_at`, `finished_at` and more |

A running job holds a lease that its process renews every 10 seconds. When the process
ends without finishing the job (it was killed, the computer was turned off), the lease
runs out 60 seconds after the last heartbeat. A direct run then becomes `interrupted`: run
the same command again to resume the capture. A queued job goes back to the queue, and
fails after three starts in all. A job whose process only slept with the computer goes on: it
stays `running`, and its `message` says so until the next heartbeat.

## maruvan jobs show

Show a job and its last events: state changes, warnings, errors, `info` messages and the
progress, at most one record every 5 seconds.

```bash
maruvan jobs show job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB
```

| Argument or option | Meaning |
|---|---|
| `JOB_ID` | The job |
| `--events N` | How many of the last events to show (default 20) |
| `--storage DIR` | Storage root |
| `--json` | The job as in `jobs list`, its `events` (oldest first) and `events_total` |

Exit code 2 when there is no such job.

## maruvan jobs cancel

Stop a running job from another terminal, process or computer that shares the storage.

```bash
maruvan jobs cancel job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB
```

```bash
maruvan jobs cancel job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB --discard
```

| Argument or option | Meaning |
|---|---|
| `JOB_ID` | The job |
| `--discard` | Move what the run saved to the trash instead of keeping it for a resume (FR-JOB-14) |
| `--storage DIR` | Storage root |
| `--json` | The job as in `jobs list`, and `trashed`: the items moved to the trash |

A queued or paused job is cancelled at once. A running one sees the request within about 2
seconds and stops as on Ctrl+C: a resumable capture keeps its state, and the same
`maruvan run` continues it. With `--discard` the partial capture goes to the [trash](#maruvan-trash-list) instead, where `maruvan trash restore` can still bring it
back; for a queued or paused job, the partial capture kept for it goes there at once. The
job becomes `cancelled`. Exit code 6 when the job has ended.

## maruvan jobs pause

Pause a job (FR-JOB-14). New in 0.2.

```bash
maruvan jobs pause job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB
```

A queued job is paused at once, and no worker takes it. A running one sees the request
within about 2 seconds and stops as on Ctrl+C: a resumable capture keeps its state. The job becomes `paused`. A strategy that cannot resume starts again when
the job is resumed. `--storage DIR` and `--json` (the job) as in `jobs cancel`. Exit code 6
when the job is not queued or running.

## maruvan jobs resume

Queue a paused job, or one that waits as `awaiting_input` after a size limit stopped its
capture, again (FR-JOB-14, FR-JOB-16). Raise the limit first.

```bash
maruvan jobs resume job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB
maruvan worker --exit-when-idle
```

[`maruvan worker`](#maruvan-worker) runs it, and a resumable capture continues where it
stopped. A job of the queue keeps its options, without `--fresh`; a paused direct run or
capture of an MCP server becomes a job of the queue that runs the stored copy of its
project. `--storage DIR` and `--json` (the job) as in `jobs cancel`. Exit code 6 when the job
is not paused or awaiting input, or its project is no longer in the storage.

## maruvan jobs watch

Follow a job: print its events as they come, until it ends.

```bash
maruvan run project.yaml --queue
maruvan jobs watch job_01JDW8Z3K4Q9M2V7N5T6R1Y0XB
```

| Argument or option | Meaning |
|---|---|
| `JOB_ID` | The job |
| `--storage DIR` | Storage root |
| `--json` | JSON Lines: each event as in `jobs show`, then a last line with `exit_code` and `job` |

The exit code is that of the job: 0 when it completed, its own exit code otherwise (1 when
it has none, 130 when it was cancelled before it ran). Ctrl+C stops watching, not the job.

## maruvan schedule list

The projects that run by themselves, the next one first. New in 0.5 (FR-SCH-01).

```bash
maruvan schedule list
```

```text
2027-01-14 03:00  default/example-org  every 1d, incremental, 22:00-06:00
paused            press/example-news   cron 0 */6 * * *
```

| Option | Meaning |
|---|---|
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `storage` and `schedules`: `project_id`, `project`, `collection`, `title`, `schedule` (the section of the project), `paused`, `problem` (why it cannot run), `next_run_at`, `last_run_at` (when the last run was due), `last_job_id`, `note` (why a run was skipped). Times are in UTC |

A project that cannot run, because its file has a mistake, is listed with the reason.

## maruvan schedule set

Give a project of the storage a schedule, or change it. New in 0.5 (FR-SCH-01, FR-SCH-02).

```bash
maruvan schedule set example-org --every 1d --incremental --window 22:00-06:00
maruvan schedule set example-news --cron "0 */6 * * *"
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Project name |
| `--every INTERVAL` | `30m`, `6h`, `1d`, `2w` or `1mo`; the shortest is `1m` |
| `--cron "M H D M W"` | Five fields of crontab, in local time; not with `--every` |
| `--incremental` / `--full` | Save only what is new or changed, or everything (the default) |
| `--full-after N` | With `--incremental`: a full capture after N incremental ones (default 30) |
| `--window HH:MM-HH:MM` | Start only in these hours; `any` takes the window away |
| `--catch-up` / `--no-catch-up` | Make up for missed runs by one run (the default), or wait for the next |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `exit_code` and the entry of `schedule list` |

The command writes the [`schedule`](project-file.md#schedule) section of the project file in the storage and
keeps its comments; what no option names stays as it is. If you keep the project file elsewhere,
write the section there too: until then `maruvan run FILE` stops with exit code 6, because the two files
differ. A paused schedule goes on. Exit code 2 when a project without a schedule gets neither `--every` nor `--cron`,
5 when the schedule is not valid or never comes, such as 31 February.

## maruvan schedule remove

Take the schedule out of the project file of the storage. New in 0.5.

```bash
maruvan schedule remove example-org
```

The project and its captures stay. Options as in `schedule list`; `--json` gives `project` and
`removed`.

## maruvan schedule pause

Stop the schedule of a project for a time, and let it go on. New in 0.5.

```bash
maruvan schedule pause example-org
maruvan schedule resume example-org
```

The project file does not change. A run that is already in the queue stays there. After `resume` an
interval counts from the last capture, so the project may run at once; what was due during the pause is not
made up for. The schedule of a project that came with a package of somebody else
([`maruvan import`](#maruvan-import)) is paused until you resume it, and so is one that
[an agent wrote](mcp.md#a-schedule-that-an-agent-writes). Options as in `schedule list`.

## maruvan schedule tick

Run the projects that are due now, then end. New in 0.5 (FR-SCH-01, FR-SCH-03). For cron, a systemd timer
or the Task Scheduler, on a computer where [`maruvan worker`](#maruvan-worker) does not run all the time:

```bash
*/10 * * * * /usr/local/bin/maruvan schedule tick --storage /srv/maruvan/storage
```

| Option | Meaning |
|---|---|
| `--workers N` | Projects run at the same time, from 1 to 64 (default 2), over all workers of the storage |
| `--storage DIR` | Storage root |
| `--json` | `exit_code`, `catalog`, `jobs`, the jobs that ended, as in `jobs list`, and `notifications`, what they told, as in [`notifications list`](#maruvan-notifications-list) |

What the runs have to tell is printed on stderr, one line `notification: …` each.

Call it as often as a run may be late. A call while another one still works does no harm. The jobs of
`maruvan run --queue` stay in the queue. Exit code 0 when every run passed or nothing was due, that of
the failed runs when they share one, otherwise 1; 130 when it was stopped.

## maruvan notifications list

What happened while nobody looked, the newest first. New in 0.5 (FR-SCH-04).

```bash
maruvan notifications list --unread
```

```text
* 2027-01-15 03:04  default/example-org  12 new, 3 changed, 1 gone
                    ntf_01JHJ0V3Q8M5N7P9R2S4T6V8WX
                    maruvan captures diff example-org cap_01JHF7... cap_01JHJ0...
* 2027-01-15 03:01  press/example-news  the run failed, 3 times since 2027-01-13: cannot reach https://news.example.org/
                    ntf_01JHJ0PZ4K6M8N1P3R5S7T9V2W
                    maruvan jobs show job_01JHJ0N...
```

A star marks what you have not read. The lines below an entry have its id and the command that shows more.
There are three kinds of notifications:

- **Changes:** a new capture found something new, changed or gone, as the [rules](#maruvan-notifications-rules)
  of its project say.
- **A scheduled run failed**, or stopped at a limit and waits for you. While you have not read it, the next
  failures of the same project are counted in it.
- **A damaged capture:** the [integrity check](#maruvan-verify) found damage that the check before did not.

Notifications stay on this computer: Maruvan sends nothing by itself. See
[Learn about changes](../guides/automation-and-agents.md#learn-about-changes) for how to get them by mail.

| Option | Meaning |
|---|---|
| `--unread` | Only those that are not read |
| `--all` | Also the captures that found a change which no rule names; not with `--unread` |
| `--project NAME` | Only of this project |
| `--limit N` | How many, from 1 to 500 (default 20) |
| `--cursor CURSOR` | The next page: `next_cursor` of the page before |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `storage`, `unread` (how many are not read in the whole storage), `notifications` and `next_cursor` |

In JSON every entry has `notification_id` (`null` for a capture that only `--all` shows), `kind` (`changes`,
`failed` or `damaged`), `at`, `read`, `project_id`, `project`, `collection` and `title`. Changes have `capture_id`,
`before` (the capture it was compared with), `changes` (the counts of
[`captures diff`](#maruvan-captures-diff)) and, with a rule for texts, `counted`: how many of the changed objects count
by it. A failure has `job_id`, `state` (`failed` or `awaiting_input`), `message`, `times` and `since`
(the first one); damage has `capture_id` and `message`. Times are in UTC.

## maruvan notifications read

Mark notifications as read; they stay in the list. New in 0.5.

```bash
maruvan notifications read ntf_01JHJ0V3Q8M5N7P9R2S4T6V8WX
maruvan notifications read --all
```

`--json` gives `read`, how many were not read before. Exit code 2 when there is no such notification. A job
that you resume with [`maruvan jobs resume`](#maruvan-jobs-resume) marks its notification by itself.

## maruvan notifications rules

Show what a project tells you, or change it. New in 0.5 (FR-SCH-04).

```bash
maruvan notifications rules example-org
maruvan notifications rules example-org --new 0 --gone 5 --text 20%
```

```text
example-org tells: changed: any, gone from 5 on, a text only if 20% of its words changed, failed runs of the schedule
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Project name |
| `--new N` | Tell when a capture finds N new objects or more, those that came back included; `0`: never |
| `--changed N` | N changed objects or more; `0`: never |
| `--gone N` | N objects or more that are gone or missing; `0`: never |
| `--text SHARE` | An object of which only the text changed counts as changed from this share of its words on, such as `20%`; `0`: any change |
| `--failed` / `--no-failed` | Tell when a scheduled run fails (the default), or not |
| `--default` | Take the rules out |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `exit_code`, `project`, `collection`, `rules` (`new`, `changed`, `gone`, `text`, `failed`) and `own`: whether the project file has them |

One rule that fits is enough. Without rules, a project with a [schedule](#maruvan-schedule-list) tells of every
change and every failed run, and a project without one tells of nothing.

The command writes the [`notify`](project-file.md#notify) section of the project file in the storage and keeps
its comments; what no option names stays as it is. If you keep the project file elsewhere, write the section
there too: until then `maruvan run FILE` stops with exit code 6, because the two files differ. The rules count from the
next capture.

## maruvan worker

Run the queued jobs of the storage (new in 0.2) and the projects whose
[schedule](#maruvan-schedule-list) is due (since 0.5).

```bash
maruvan worker
maruvan worker --workers 4 --exit-when-idle
```

| Option | Meaning |
|---|---|
| `--workers N` | Jobs run at the same time, from 1 to 64 (default 2) |
| `--exit-when-idle` | Stop once nothing is left to take and nothing runs, for scripts and cron |
| `--verify-every DAYS` | Check captures that were not checked for this many days (default 30); `0` turns the integrity checks off |
| `--storage DIR` | Storage root |
| `--json` | At the end: `exit_code`, `catalog`, `jobs`, the jobs that ended or went back to the queue, as in `jobs list`, and `integrity_checks`: per check `job_id`, `captures` (how many) and `damaged`, entries as in `maruvan verify --json`; `notifications`, what the jobs told, as in [`notifications list`](#maruvan-notifications-list) (since 0.5) |

The worker takes the jobs added by `maruvan run --queue`, the highest `--priority` first,
then the oldest, and runs each as a `maruvan run` process of its own. The limit is common:
at most `--workers` queued jobs run at the same time however many workers share the
storage, the captures of [MCP servers](mcp.md#jobs) included, and a job waits while another
job of its project runs. The jobs of an MCP server are its own: a worker never takes them. The runs get the
environment of the worker: set the variables of `${VAR}` in the project files there.
Their progress goes to the catalog; follow it with `maruvan jobs watch` or `maruvan jobs
list`. On stderr the worker prints a line when a job starts and when it ends, and since 0.5 a line
`notification: …` for what a run has to tell.

A project whose schedule is due becomes a job of the queue with a low priority, so what you queue goes
first. Runs that were missed while the computer was off are made up for by one run. A project that
is still running, waits in the queue or is paused skips the run. When the network fails, a scheduled job is
tried again after one minute and after ten more; the jobs that you queue end at once with the error.
Without any network connection, jobs wait until there is one (FR-NET-08); imports and sites of this
computer go on.

A job whose run ends without recording it, because the project became invalid or a tool
is missing, gets the exit code of the run. When the worker is killed, its runs go on and
record their jobs. When both are gone, the job goes back to the queue once its lease runs
out, and fails after three starts.

Ctrl+C or SIGTERM stops the worker: it stops its runs as Ctrl+C would and puts their jobs
back in the queue, without counting the attempt. A resumable capture continues when a
worker takes the job again. A second Ctrl+C kills the runs. Exit code 0, or 130 when the
worker was stopped.

When the disk of the storage goes away, the worker prints a warning, stops its runs and
waits (FR-STO-14). When the disk is back, their jobs return to the queue, without counting
the attempt, and go on. With `--exit-when-idle` the worker does not wait and exits with
code 8.

When it starts and once a day after that, the worker also starts
[`maruvan verify --due`](#maruvan-verify) (FR-STO-16): one process with a low priority
beside the jobs, which does not take one of the `--workers` places. The worker prints a
warning for each damaged capture. The first check of a storage reads every capture older
than 30 days. With `--exit-when-idle` the worker waits for the check to end.

## maruvan serve

Open the interface in your browser, on this computer only: save a link, follow the capture, open
it. How to use it: [The interface in the browser](../guides/interface.md). New in 0.3.

```bash
maruvan serve
maruvan serve --port 8730 --no-open
```

| Option | Meaning |
|---|---|
| `--port N` | Port on `127.0.0.1`; by default a free one. There is no option for another address |
| `--workers N` | Captures run at the same time, from 1 to 64 (default 2), over all workers of the storage |
| `--verify-every DAYS` | As in `maruvan worker`: check captures that were not checked for this many days (default 30); `0` turns the integrity checks off |
| `--open` / `--no-open` | Open the address in the default browser (the default), or only print it |
| `--storage DIR` | Storage root. A folder that is missing or empty becomes a storage |
| `--json` | One line when the server is ready: `url`, `storage`, `opened`, `pid`, and `log`, the path of the log file (`null` when it cannot be written) |

The command runs until Ctrl+C. It also runs the queued jobs and the projects whose schedule is due, as
[`maruvan worker`](#maruvan-worker) does, each as a process of its own, so a capture that
fails does not touch the server. Captures that you start in a terminal show up in the
interface too.

**The address is a key.** It holds a token that is new in every run, and whoever has the
address can use the interface while the command runs. The token goes with every request in a
header, never in a cookie, and the server refuses requests of other websites and other
computers. The browser that the command opens gets a code that works once, for two minutes,
because other users of the computer can see how a program was started. A saved page that you
open from the interface has an address of its own and reaches neither the interface nor other
captures: see [View a capture](../guides/export.md#view-a-capture).

Ctrl+C, SIGTERM or closing the terminal window stops the captures and puts their jobs back in
the queue: the next `maruvan serve` or `maruvan worker` goes on with them. A second Ctrl+C
kills them. When the disk of the storage goes away, the server stays and waits for it.

Errors, warnings and the jobs that the server ran are in a
[log file](storage-and-environment.md#log-folder), also after the terminal is closed.

Exit codes: 0 after Ctrl+C, 6 when the port is taken or the folder has other files and is not
a storage, 8 when the storage is away.

## maruvan captures list

List the captures of a project, newest last, including interrupted ones.

```bash
maruvan captures list example-org
```

| Argument or option | Meaning |
|---|---|
| `PROJECT` | Project name |
| `--storage DIR` | Storage root |
| `--collection NAME` | Collection, when the name is not unique |
| `--json` | Captures as JSON |

The last column is the last [integrity check](#maruvan-verify): `ok on DATE` or `DAMAGED on
DATE`, empty before the first one. In JSON it is `integrity`: `checked_at`, `valid` and
`problems`, how many, or `null`. `normalized` is there when
[`maruvan normalize`](#maruvan-normalize) rebuilt the entities: `created_at`,
`maruvan_version` and `entities`, how many.

## maruvan captures show

Show a summary of a capture: id, path, status, strategy, start and end times, bytes,
entities and whether it has a web part, then its
[annotations](#maruvan-annotations-add). With `--json`, print its provenance manifest
(`maruvan.json`).

```bash
maruvan captures show example-org
```

| Argument or option | Meaning |
|---|---|
| `CAPTURE` | Capture id, project name (its latest capture) or a path to a capture folder |
| `--storage DIR` | Storage root |
| `--collection NAME` | Collection |
| `--json` | The manifest as JSON |

## maruvan captures diff

Compare two captures of a project: what is new, changed and gone at the source. New in 0.5
(FR-DIFF-01, FR-DIFF-02, FR-DIFF-03).

```bash
maruvan captures diff example-org
maruvan captures diff example-org cap_01JDX0A1B2C3D4E5F6G7H8J9KM --change gone
maruvan captures diff example-org --kind page --text
```

| Argument or option | Meaning |
|---|---|
| `PROJECT` | Project name |
| `FROM` | Capture id (`cap_...`) or capture folder. Without it the last two captures are compared |
| `TO` | The other capture; the last one of the project by default. The order does not matter: the earlier capture is always `from` |
| `--change CHANGE` | List only what is `new`, `changed`, `gone`, `returned` or `missing` |
| `--kind KIND` | List only this kind, such as `page`, `post`, `message`, `file` |
| `--text` | Show where the texts of changed objects differ |
| `--limit N` | Objects per page (default 100) |
| `--cursor CURSOR` | The next page: `next_cursor` of the page before |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | Machine-readable output |

```text
from: cap_01JDX0A1B2C3D4E5F6G7H8J9KM  2026-11-27T10:00:05Z  web.site.http, complete
to:   cap_01JE2Q7B3C4D5E6F7G8H9J0KMN  2026-12-04T10:00:03Z  web.site.http, complete
1 new, 1 changed, 1 gone
new       page     https://example.org/news/12  Winter hours
changed   page     https://example.org/visit  Visit us  (text)
    The museum is open every day from [-9 to 18-] {+10 to 17+} except Monday
gone      page     https://example.org/news/3  Autumn hours
```

The command compares the source at two moments, not two folders, by the rules of the
[history of a project](storage-and-environment.md#history-of-a-project). So a page that a capture
missed is not listed as gone, and *missing* waits for the next capture. What was changed and
changed back between the two captures, or came and went, is not listed; compare the captures in
between, or ask for the [history](#maruvan-captures-history) of one object. The tab **Changes** of the [interface](../guides/interface.md#see-what-changed) has the same
lists. When the later capture is partial, or does not say what it checked, a note says
that not everything that is gone may be listed.

Pages that `web.page.browser` recorded also have a screenshot. The command names the files of both captures after the list, and
says when they are the same picture. A page is listed there whether its text differs or not.

With `--text`, words that only the earlier text has are in `[-…-]`, words that only the later one has
in `{+…+}`, with a little of the text around them; `…` stands between the places. White space and line
breaks are not a difference. Files are compared by their SHA-256; `--text` does not look into documents.

In JSON:

| Field | Meaning |
|---|---|
| `project` | `id`, `name`, `collection` |
| `from`, `to` | Each capture: `capture_id`, `path`, `started_at`, `status`, `strategy`, and `checked`: whether it says what it checked |
| `counts` | How many objects are `new`, `changed`, `gone`, `returned`, `missing`, whatever is chosen with `--change` and `--kind` |
| `kinds` | The same for every kind |
| `total` | How many objects fit `--change` and `--kind` |
| `items` | The page: `change`, `kind`, `native_id`, `url`, `title`, `snippet` (the beginning of the text, when there is no title), `created_at`, `before` and `after` |
| `next_cursor` | For `--cursor`, together with the ids of the two captures; `null` on the last page |
| `screenshots` | Since 0.7: the pages with a screenshot in one of the captures: `url`, `title`, `same` (both files are the same), `before` and `after` with `path`, `width`, `height` and `whole` (the picture shows the page down to its end), or `null`. Empty on the pages after the first |
| `errors` | Damaged captures, which take no part: `capture`, `error` |

`before` and `after` lead to the two versions: `capture_id` and `entity_id`, `title`, and `file` with
`size` and `sha256` for a saved file. The capture may be an earlier one, when the compared capture did
not save the object again. They are `null` when there was no such version or nobody saved it. An object with
both has `fields`: which of `title`, `text`, `content` (of a file) and `attachments` differ, and
`attachments` with `added` and `removed`. With `--text` it has `places`: each is a list of runs with
`op` (`same`, `removed`, `added`) and `text`; and `text_share`, the share of the words that differ, from 0 to 1.

The exit code is 0 with and without differences, 2 when there are no two captures to compare, a
capture belongs to another project or the cursor to another comparison, 5 when a named capture is damaged.

## maruvan captures state

Show what a project had at the time of a capture. New in 0.5 (FR-VER-06).

```bash
maruvan captures state example-org
maruvan captures state example-org 2026-11-30
maruvan captures state example-org cap_01JDX0A1B2C3D4E5F6G7H8J9KM --state gone --kind page
```

| Argument or option | Meaning |
|---|---|
| `PROJECT` | Project name |
| `CAPTURE\|DAY` | Capture id (`cap_...`) or capture folder, or a day: the last capture made by the end of that day on the clock of this computer. Without it, the last capture |
| `--state STATE` | List only what is `there`, `missing` or `gone`. Without it, what is there and missing |
| `--kind KIND` | List only this kind, such as `page`, `post`, `message`, `file` |
| `--limit N` | Objects per page (default 100) |
| `--cursor CURSOR` | The next page: `next_cursor` of the page before |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | Machine-readable output |

```text
at:   cap_01JDX0A1B2C3D4E5F6G7H8J9KM  2026-11-27T10:00:05Z  web.site.http, complete
3 there, 1 gone
there     page     https://example.org/  Example museum  (changed 2026-11-20T10:00:04Z)
there     page     https://example.org/visit  Visit us
there     page     https://example.org/news/3  Autumn hours
```

The state is what all captures up to this one say together, by the rules of the
[history of a project](storage-and-environment.md#history-of-a-project). So a page that this capture
missed is listed, in the version that an earlier capture saved. What only a later capture found out is
not told: *missing* are the objects that disappeared with many others and that the next capture had
to confirm.

In JSON:

| Field | Meaning |
|---|---|
| `project` | `id`, `name`, `collection` |
| `at` | The capture: `capture_id`, `path`, `started_at`, `status`, `strategy`, and `checked`: whether it says what it checked |
| `counts`, `kinds` | How many objects were `there`, `missing` and `gone`, in all and for every kind, whatever is chosen |
| `total` | How many objects fit `--state` and `--kind` |
| `items` | The page: `state`, `kind`, `native_id`, `url`, `title`, `snippet` (the beginning of the text, when there is no title), `created_at`, `first_seen_at`, `changed_at`, `deleted_detected_at` and `version` |
| `next_cursor` | For `--cursor`, together with the id of the capture; `null` on the last page |
| `errors` | Damaged captures, which take no part: `capture`, `error` |

The three times are the starts of the captures that found it: Maruvan does not know when the source was
changed. `changed_at` is `null` for the first version. `version` leads to the entity: `capture_id`,
`entity_id`, `title`, and `file` with `size` and `sha256` for a saved file. For what is gone it is the last
version. It is `null` when no capture had saved the object by then.

The exit code is 2 when the project has no capture made by that day, the capture belongs to another
project or the cursor to another capture, and 5 when the named capture is damaged.

## maruvan captures timeline

Shows how many objects a project had at each of its captures, and what each capture found. New in 0.7 (FR-DIFF-04).

```bash
maruvan captures timeline example-org
maruvan captures timeline example-org --kind page
```

| Argument or option | Meaning |
|---|---|
| `PROJECT` | Project name |
| `--kind KIND` | Count only this kind, such as `page`, `post`, `message`, `file` |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | Machine-readable output |

```text
2026-11-20T10:00:04Z  cap_01JCZQ4D5E6F7G8H9J0KMNPQRS        412  412 new
2026-11-27T10:00:05Z  cap_01JDX0A1B2C3D4E5F6G7H8J9KM        415  5 new, 1 changed, 2 gone
2026-12-04T10:00:03Z  cap_01JE2Q7B3C4D5E6F7G8H9J0KMN        429  14 new
```

The number is what [`maruvan captures state`](#maruvan-captures-state) says is `there`: what all captures up to that one say
together. So a capture that missed a page does not make it fewer. The tab **Changes** of the
[interface](../guides/interface.md#see-what-changed) draws it.

In JSON, `project` has `id`, `name` and `collection`, and `captures` lists the captures, the oldest first: `capture_id`, `started_at`,
`checked` (whether it says what it checked), `counts` (`there`, `missing`, `gone`), `changes` (`new`, `changed`, `gone`, `returned`,
`missing`) and `kinds` with both for every kind, whatever `--kind` is. `errors` names the damaged captures, which take no part.

The exit code is 0, also for a project without captures.

## maruvan captures history

Show when a page, a message or a file came, changed and went. New in 0.5 (FR-VER-06).

```bash
maruvan captures history example-org https://example.org/visit --text
```

| Argument or option | Meaning |
|---|---|
| `PROJECT` | Project name |
| `OBJECT` | The address of the object, or its `native_id` as [`maruvan captures state`](#maruvan-captures-state) lists it |
| `--kind KIND` | Its kind, when several objects have this address or `native_id` |
| `--text` | Show where the text differs from the version before |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | Machine-readable output |

```text
there     page     https://example.org/visit  Visit us  (first seen 2026-11-13T10:00:02Z; last seen 2026-12-04T10:00:03Z)
2026-11-13T10:00:02Z  cap_01JCK4M5N6P7Q8R9S0T1V2W3X4  new
2026-12-04T10:00:03Z  cap_01JE2Q7B3C4D5E6F7G8H9J0KMN  changed  (text)
    The museum is open every day from [-9 to 18-] {+10 to 17+} except Monday
```

Only captures that found something new about the object are listed. `new`, `changed`, `gone`, `returned`
and `missing` mean the same as in [`maruvan captures diff`](#maruvan-captures-diff). `seen` is not a
change: the object was found again after *missing*, or saved for the first time after a capture had only
named it.

In JSON, `object` has the fields of an item of `captures state` and `last_seen_at`, with the title of the last
version and without `version`. `events` has `event`, `capture_id`, `started_at` and `version`, which is
`null` when that capture did not save one. An event with a version has `fields`, `attachments` and, with
`--text`, `places` as in `captures diff`, compared with the version before; the first one has none of them. `errors` names the
damaged captures.

The exit code is 2 when no capture has the object, or when `--kind` is needed.

## maruvan captures queue

Show the URL queue of a running or interrupted crawl, to spot a crawler trap such as an
endless calendar. Works for `web.site.http`; the queue exists only until the capture
finishes.

```bash
maruvan captures queue example-org --group-by prefix
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | Project name (its latest unfinished capture) or a capture path |
| `--status STATUS` | Only URLs with this status: `queued`, `active`, `done`, `failed` or `skipped` |
| `--host HOST[:PORT]` | Only URLs of this host |
| `--group-by host\|prefix` | A summary by host or by path prefix instead of single URLs |
| `--limit N` | URLs or groups to show (default 50) |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | Machine-readable output |

## maruvan captures delete

Move captures to the trash of the storage. New in 0.2
(FR-STO-09).

```bash
maruvan captures delete cap_01JDX0A1B2C3D4E5F6G7H8J9KM
maruvan captures delete ~/maruvan/storage/collections/default/projects/example-org/captures/20261127T100005Z-cap_01JDX0A1B2C3D4E5F6G7H8J9KM.partial
```

| Argument or option | Meaning |
|---|---|
| `CAPTURE...` | Capture ids (`cap_...`) or capture folders, finished or interrupted. A project name is refused: `maruvan project delete` moves a whole project |
| `--with-dependents` | Delete also the incremental captures that stand on these (since 0.5) |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `trashed`: each item as in `trash list` |

The package moves as it is to `<storage>/trash/<deleted>-<capture id>/`, with
`maruvan-trash.json` beside it: where it was, when it was deleted, its size. Nothing is
deleted for good until you run [`maruvan trash empty`](#maruvan-trash-empty). A capture of a
project that runs now is refused with exit code 6. The catalog follows the move, and
searches stop finding the capture. The other captures of the project are compared again (since
0.5): this may take a while for a large project, and Ctrl+C is safe then.

An [incremental capture](#only-what-changed) cannot be read whole without the captures it stands on.
The command names such captures and stops with exit code 6 until you name them too or add
`--with-dependents` (FR-VER-08).

## maruvan captures keep

Show which captures of a project stay, or change the rules. New in 0.5 (FR-SCH-06).

```bash
maruvan captures keep example-org
maruvan captures keep example-org --last 10 --daily 30 --weekly all
```

```text
example-org keeps: the last 10, one a day for 30 days, one a week, those with the last copy of something
stays  2026-12-27 03:00  cap_01JE2M7Q8R9S0T1V2W3X4Y5Z6A  complete  last, daily, weekly
stays  2026-11-02 03:00  cap_01JBNT5C6D7E8F9G0H1J2K3M4N  complete  the last copy of 3 objects
goes   2026-10-29 03:00  cap_01JBC9P0Q1R2S3T4V5W6X7Y8Z9  complete
1 capture goes to the trash after the next capture, or now with `maruvan captures prune example-org`
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Project name |
| `--last N` | Keep the last N captures; `0`: no such rule |
| `--daily N` | Keep the last capture of a day, for the last N days that have one; `all`: of every day; `0`: no such rule |
| `--weekly N`, `--monthly N`, `--yearly N` | The same for weeks (from Monday), months and years |
| `--only-copies` / `--no-only-copies` | Keep also a capture that has the last copy of something (the default), or let it go |
| `--all` | Take the rules out: every capture stays |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `project`, `collection`, `rules` (null without rules), `captures` with `capture_id`, `stays`, `reasons` and `objects`, `goes`, the ids of those that go, and `blocked`: why nothing goes now |

Without rules every capture stays. With rules, `maruvan run` moves the others to the
[trash](#maruvan-trash-list) after each new capture. Changing the rules moves nothing by itself.

Some captures stay whatever the numbers say, and the list names the reason:

- `only_copies`: it has the last copy of something, such as a page that is gone since;
- `annotated`: it, or something in it, has an [annotation](#maruvan-annotations-add). This is the way to keep a
  capture for good;
- `needed`: an [incremental capture](#only-what-changed) that stays cannot be read whole without it;
- `proof`: it alone knows that something is gone. The next capture takes that over, then it may go.

A partial capture never takes the place of a complete one: the rules count all captures, and once more only
the complete ones. While a capture of the project is damaged, nothing goes.

The command writes the [`keep`](project-file.md#keep) section of the project file in the storage and keeps its
comments; what no option names stays as it is. If you keep the project file elsewhere, write the section there
too: until then `maruvan run FILE` stops with exit code 6, because the two files differ.

## maruvan captures prune

Move the captures that the rules do not keep to the trash now, without a new capture. New in 0.5
(FR-SCH-06).

```bash
maruvan captures prune example-org --dry-run
maruvan captures prune example-org
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Project name |
| `--dry-run` | Only say which captures would go |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | As `maruvan captures keep`, and `trashed`: each item as in `trash list` |

Exit code 2 when the project has no rules, 6 when it runs now. The disk gets its space back when you empty the
trash: `maruvan trash empty --expired`.

## maruvan project rename

Rename a project of the storage. New in 0.2 (FR-PRJ-12).

```bash
maruvan project rename example-org example-org-site --file example-org.yaml
```

| Argument or option | Meaning |
|---|---|
| `NAME` | The current name |
| `NEW_NAME` | The new name: lowercase Latin letters, digits and hyphens |
| `--file PATH` | Your own project file: write the new name there too. A file of another project is refused |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `project_id`, `collection`, `old_name`, `name`, `project_dir`, `file`, `trash_items` |

The project keeps its `id` and its captures. Its folder takes the new name, the stored copy
of the project file gets it, comments and all, and so does your file with `--file`. The
catalog follows, its jobs included, and captures of the project waiting in the trash return
to it under the new name.

A file that still has the old name, run later, stops with exit code 6 and names the new
name, instead of making an empty project of the old name. `maruvan run --force` makes a new
project of the old name on purpose. Exit code 6 also when the new name is taken in the
collection or the project runs now; 2 for a name that is not valid.

## maruvan project upgrade

Bring project files to the format of this release. Since 0.5 (FR-PRJ-13).

```bash
maruvan project upgrade example-org.yaml
```

| Argument or option | Meaning |
|---|---|
| `TARGETS…` | Project files, folders with them, or names of stored projects |
| `--all` | Every project of the storage |
| `--dry-run` | Only say what would change |
| `--storage DIR`, `--collection NAME` | Where to look for names and `--all` |
| `--json` | `exit_code`, `dry_run`, and per file `path`, `from`, `to`, `changed`, `backup`, `problems`, or `error` |

Older files work without this. An upgrade is for using the new fields in them, such as `notify` or `keep`: they need
`maruvan: "1.3"`. Only the version changes, the rest stays as you wrote it. The file as it was is kept beside it,
as `project.yaml.1.0.bak`.

A file that would have an error in the new format is left as it is (exit code 5), and so is one of a newer Maruvan or
one that is not a project (2). A stored project that runs now is exit code 6. After an upgrade of the stored copy
your own file still runs without a conflict.

## maruvan project delete

Move a project with all its captures to the trash of the storage (FR-STO-09).

```bash
maruvan project delete example-org
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Project name |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `trashed`: the item as in `trash list` |

Your own project file outside the storage is not touched: running it again makes a new
project. A project that runs now is refused with exit code 6. The history of its jobs stays
in the catalog.

## maruvan trash list

List the trash: each item with its id, kind (`capture` or `project`), where it was, its
size and when it was deleted (FR-STO-09).

```bash
maruvan trash list
```

| Option | Meaning |
|---|---|
| `--storage DIR` | Storage root |
| `--json` | `items` (`id`, `kind`, `path`, `original`, `deleted_at`, `expires_at`, `expired`, `bytes`, `files`, `project_id`, `project_name`, `collection`, `capture_id`, `reason`: `keep` when the rules of the project put it there) and `bytes`, the total |

An item is `expired` once it has been in the trash for 30 days. Maruvan never deletes it by
itself: `maruvan trash empty --expired` does, when you ask.

## maruvan trash restore

Move items of the trash back where they were (FR-STO-09).

```bash
maruvan trash restore cap_01JDX0A1B2C3D4E5F6G7H8J9KM
maruvan trash restore example-org
```

| Argument or option | Meaning |
|---|---|
| `ITEM...` | Trash ids, capture ids, project ids, or names of deleted projects |
| `--storage DIR` | Storage root |
| `--json` | `restored`: each item with its new `path` |

A place that is taken again, such as a new project of the same name, is refused with exit
code 6. A capture needs its project in the storage: restore the project first. One that the
[rules of its project](#maruvan-captures-keep) put into the trash goes there again after the next capture:
annotate it, or change the rules.

## maruvan trash empty

Delete items of the trash for good (FR-STO-09). This cannot be undone.

```bash
maruvan trash empty --expired
maruvan trash empty 20261221T074522Z-cap_01JDX0A1B2C3D4E5F6G7H8J9KM --yes
```

| Argument or option | Meaning |
|---|---|
| `ITEM...` | Only these items; all items by default |
| `--expired` | Only items kept for 30 days or longer |
| `--yes` | Delete without asking |
| `--storage DIR` | Storage root |
| `--json` | `deleted` (ids) and their `bytes`; without `--yes`, exit code 2 with `message`, `items` and `bytes` |

In a terminal the command lists the items and asks to confirm their count and size. The disk may
get less space back: files that another capture
[has too](storage-and-environment.md#files-that-captures-share) stay there.
Without a terminal, or with `--json`, it deletes nothing, prints what it would delete and
exits with code 2 until you run it again with `--yes` (FR-AGT-08).

## maruvan storage show

Show which folder is the storage, what chose it and whether it is there (FR-STO-14). New in 0.2.

```bash
maruvan storage show
```

| Option | Meaning |
|---|---|
| `--storage DIR` | Look at this storage |
| `--json` | `exit_code`, `storage`, `source` (`option`, `environment`, `setting` or `default`), `config` (the settings file), `exists`, `available` and `message` |

Exit code 8 when the storage of the setting is not there, for example because its disk is
not connected; 6 while the storage is being moved.

## maruvan storage usage

Show what the storage takes on the disk: by part, kind of data, collection and project (FR-STO-10). New in 0.7.

```bash
maruvan storage usage
```

| Option | Meaning |
|---|---|
| `--limit N` | Projects to show, the largest first. 20 by default |
| `--storage DIR` | Storage root |
| `--json` | `storage`, `counted_at`, `bytes`, `files`, `shared`, `unread`, `disk` (`free`, `total`, `reserve`), `parts`, `kinds`, `collections` and `projects`, each with `bytes` and `files`. A project also has `collection`, `name`, `project_id` and `unfinished`, the bytes of its interrupted captures. `--limit` does not change it |

- The numbers are the space on the disk, not the sizes of the files. A file that captures
  [share](storage-and-environment.md#files-that-captures-share) counts once, and `shared` is what the others would take. On
  Windows they are the sizes of the files, and a hard link counts once.
- The parts are `captures`, `trash`, `derived` (the search index, the history of changes and entities that were
  built again), `catalog` (with its copies) and `other`. The bytes of `trash` are what `maruvan trash empty` gives back.
- The kinds divide the captures: `web`, `video`, `audio`, `image`, `document`, `archive`, `data` (descriptions, lists and
  logs) and `other`. What is inside a WARC file is `web`.
- `unread` counts files and folders that could not be looked at.

The command changes nothing. 100,000 files take about a second on an SSD. Exit code 8 when the storage is not there.

## maruvan storage use

Keep projects and captures in another folder from now on. New in 0.2.

```bash
maruvan storage use /Volumes/Archive/maruvan
```

| Argument or option | Meaning |
|---|---|
| `FOLDER` | A storage that exists, or a new or empty folder to make one in |
| `--json` | `exit_code`, `storage`, `previous`, `created` and `config` |

The command writes `storage:` into the
[settings file](storage-and-environment.md#the-settings-file) and moves nothing: what was
stored before stays in the old folder. Exit code 6 when the folder holds other files, 8 when
it cannot be made.

## maruvan storage move

Move the storage with everything in it to another folder, on any disk. New in 0.2.

```bash
maruvan storage move /Volumes/Archive/maruvan
maruvan storage move /mnt/archive/maruvan --yes --json
```

| Argument or option | Meaning |
|---|---|
| `FOLDER` | A new or empty folder |
| `--keep-old` | Copy, and leave the old folder as it is; the setting changes as it does without this option |
| `--yes` | Move without asking |
| `--storage DIR` | Move this storage instead of the default one |
| `--json` | `exit_code`, `from`, `to`, `files`, `bytes`, `same_disk`, `continues`, `copied`, `kept`, `config` and `leftover`; without `--yes`, exit code 2 with `message` and `plan` |

- On the same disk the folder is renamed. To another disk every file is copied and compared
  by SHA-256, and the old folder is deleted only after the whole copy is there. Files that several
  captures have [share their space](storage-and-environment.md#files-that-captures-share) on the new
  disk too, when it can (since 0.5).
- After an interruption run the same command again: it goes on. Until then the old storage
  is whole, and other commands refuse both folders with exit code 6.
- If the setting named the old folder, or the storage was the default one, the setting names
  the new one afterwards. Change `MARUVAN_STORAGE` and `--storage` in your scripts and in the
  settings of MCP clients yourself.
- Exit code 6 while jobs run in the storage, or when the folder holds other files. Queued and
  paused jobs move with it.

In a terminal the command asks first. Without a terminal, or with `--json`, it moves nothing
and exits with code 2 until you run it again with `--yes` (FR-AGT-08).

## maruvan verify

Check captures against their BagIt manifests: the sha256 of every payload and tag file,
`Payload-Oxum`, missing files, and files under `data/` that no manifest lists. The command
only reads the captures. The [catalog](storage-and-environment.md#layout) keeps the last
check of each finished capture of the storage (since 0.2).

```bash
maruvan verify example-org
maruvan verify --all --json
maruvan verify --due
```

| Argument or option | Meaning |
|---|---|
| `TARGETS…` | Capture ids, project names (all their finished captures) or paths to capture folders. A path may be any BagIt bag, such as a package written with `--no-register --output` |
| `--all` | Every finished capture in the storage |
| `--due` | Captures that were not checked for `--max-age` days, the longest waiting first |
| `--max-age DAYS` | With `--due`: days between two checks of a capture (default 30); `0` means all captures |
| `--damaged` | Captures whose last check found damage |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `valid` and one entry per capture: `path`, `capture_id`, `valid`, `files`, `bytes`, `problems` (`kind`, `path`, `message`); with `--due` also `job_id`, null when nothing was due |

Give targets, `--all`, `--due` or `--damaged`: one of them. Problem kinds are `missing`,
`changed`, `unreadable` (the disk returned an error), `extra`, `oxum`, `format` and
`unsafe_path`. Exit code 0 means every capture matches; 5 means at least one does not; 2
means no target, a target that was not found, or options that do not go together.

`--due` is for a schedule (FR-STO-16). [`maruvan worker`](#maruvan-worker) runs it by
itself; without a worker, run it from cron or another scheduler. The first check of a new
capture is due 30 days after its end. The check is a [job](#maruvan-jobs-list) of kind
`verify`: `maruvan jobs cancel` or Ctrl+C stops it (exit code 130), and the next one goes on
with the captures it did not reach. Exit code 6 means such a check already runs; 8 means
there are no captures at the storage, for example because its disk is not connected.

A damaged capture stays known: `maruvan run`, `maruvan jobs` and `maruvan worker` print a
warning on stderr until a later check of the capture passes, or until you delete it. See
[When a capture is damaged](../guides/automation-and-agents.md#when-a-capture-is-damaged).

## maruvan normalize

Rebuild the entities of finished captures from their raw files, without a request to the
source (FR-ENT-03, FR-ENT-07). New in 0.2. Use it after an update
of Maruvan that reads pages, messages or posts better: captures made before gain from it too.

```bash
maruvan normalize example-org --dry-run
maruvan normalize example-org
maruvan normalize --all --json
```

| Argument or option | Meaning |
|---|---|
| `TARGETS…` | Capture ids, project names (all their finished captures) or paths to capture folders of the storage |
| `--all` | Every finished capture in the storage |
| `--dry-run` | Say what would change and write nothing |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `dry_run` and `captures`: per capture `capture_id`, `path`, `strategy`, `normalizer`, `status`, `entities`, `added`, `removed`, `changed`, `message` |

The package stays as it is, with its checksums. Entities that differ from those of the
package go to [`normalized/`](storage-and-environment.md#layout) of the storage, and
[`maruvan search`](#maruvan-search), the `jsonl`, `csv` and `html` exports, annotations and
the MCP server read them from there. An entity keeps its id, so annotations stay with it. A
second run gives the same result.

| `status` | Meaning |
|---|---|
| `same` | The package has these entities already; nothing is kept beside it |
| `rebuilt` | The entities differ and were written (with `--dry-run`: would be written) |
| `current` | An earlier run has written the same entities |
| `unsupported` | The strategy has no normalizer |
| `failed` | The raw files could not be read, see `message`; what an earlier run wrote stays |

Every built-in strategy has a normalizer; for the strategy of a plugin it comes with the
plugin. `maruvan plugins list` shows the normalizers that are installed.

Since 0.4, a website that `web.site.http` saved gets entities of its documents, such as PDF and
office files, which [the search](#text-of-documents) finds. A capture made by an earlier version has
none until `maruvan normalize`, and neither has one that an earlier version began and this one
finished:

```bash
maruvan normalize --all
```

A few things only the moment of capture knew: the text on the screen of a browser, the place
of a message in a mailbox, the path of a file in a Google Takeout archive. Captures of 0.2 and
later keep them under `data/raw/`. For a capture of Maruvan 0.1 they come from the entities
of its package, so the text of a page from `web.page.browser` stays as it was read then.

Exit codes: 1 when a capture `failed` (the others are done), 2 when all the named captures
are `unsupported`, a target was not found or no target was given, 0 otherwise. With `--all`
the captures without a normalizer are only counted.

## maruvan export

Export a capture: to a single file, or to a static HTML view.

```bash
maruvan export example-org --format wacz -o example-org.wacz
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | Capture id, project name (its latest capture) or a path |
| `--format FORMAT` | `wacz` for web captures; `bagit` (a ZIP of the whole package, the default) for any capture; `jsonl` or `csv` for normalized entities; `html` for a static HTML view |
| `-o`, `--output PATH` | Output file. For `html`, a folder, or a ZIP if the path ends in `.zip`. By default `<project>-<timestamp>.<wacz\|zip\|jsonl\|csv>`, or a folder `<project>-<timestamp>-view`, in the current folder. Never inside the capture |
| `--files` / `--no-files` | `html` only: copy the media and files the entities point to into the view (the default) or leave them out |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `path`, `format`, `bytes`, `capture`, `warnings` |

Before exporting a capture made with credentials, or an import of a personal archive
(`import.mail`, `import.google.takeout`, `import.telegram_desktop` of a chat that is not public, `import.wparc` of a dump with a login), the command warns that it may contain personal
data of other people. What each format holds: [Export](../guides/export.md).

## maruvan view

Look at a capture in your browser, without a network. New in 0.3.

```bash
maruvan view example-org
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | Capture id, project name (its latest capture) or a path |
| `--open` / `--no-open` | Open the address in the default browser (the default), or only print it |
| `--replay` / `--static` | Show the web copy, or the entities as in `maruvan export --format html`. By default a website is replayed, and everything else is shown as entities |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | One line when the view is ready: `url`, `capture`, `mode` (`replay` or `static`), `opened`, `pid`, `warnings` (since 0.5) |

The command serves the capture on `127.0.0.1` until Ctrl+C and only reads it. The address has
a secret that is new in every run: whoever has the address can see the capture while the
command runs. Replaying a website needs the `view` extra (see
[installation](../getting-started/installation.md#optional-replaying-saved-websites)). How it
works and what it keeps saved pages from: [View a capture](../guides/export.md#view-a-capture).

Exit codes: 0 after Ctrl+C, 2 when the target is not found or has no web copy for `--replay`,
4 when a website needs the `view` extra, 8 when the storage is away.

## maruvan import

Bring captures of another computer into the storage, the web archives of other programs, mirrors of websites, chats that
Telegram Desktop exported, and the output of wparc and ydiskarc. New in 0.2 (FR-IMP-06); web archives (FR-IMP-02), Telegram
(FR-IMP-03), the output of tools (FR-IMP-04) and mirrors (FR-IMP-07) since 0.7.

```bash
maruvan import example-org.zip
maruvan import /media/usb/exports --storage ~/archive
maruvan import old-site.wacz
maruvan import ChatExport_2026-12-30
maruvan import ~/mirrors/example.org
maruvan import ~/archive/blog.example.org
```

| Argument or option | Meaning |
|---|---|
| `PATHS…` | Packages of Maruvan: ZIP files of [`maruvan export --format bagit`](#maruvan-export), capture folders copied as they are, or folders with them (a project folder with its `captures/` too). Since 0.7 also [web archives](#web-archives): `.warc`, `.warc.gz`, `.warc.xz` and `.wacz` files, or folders with them; [mirrors of websites](#mirrors-of-websites): the folder that HTTrack or wget wrote, or a folder with several of HTTrack; [exports of Telegram Desktop](#telegram-exports): the folder, its `result.json` or a ZIP file with the folder; and the [output of wparc and ydiskarc](#output-of-wparc-and-ydiskarc): its folder, or a folder with several |
| `--chat CHAT` | Number or exact name of a chat in the export of a Telegram account. Can be given several times. New in 0.7 |
| `--all-chats` | Every chat of such an export, each as a project of its own. Not with `--chat`. New in 0.7 |
| `--storage DIR` | Storage root; made when it does not exist |
| `--json` | `exit_code`, `storage` and `packages`: each with `source`, `state` (`imported`, `present`, `failed`) and `exit_code`; then `capture_id`, `capture` (its folder), `project` (`id`, `name`, `collection`, `new`), `files`, `bytes` and `warnings`, or `message` and `problems`. A web archive, a mirror, a Telegram chat and the output of a tool also have the `status` of the capture (`complete` or `partial`). When a chat has to be chosen, the failed item has `chats`, each with `id`, `title`, `type` and `bytes` |

A capture goes into the project with the same `id`, whatever that project is called here.
Without such a project, one is made from the `project.yaml` of the package, the newest one
when several packages are imported. The capture keeps its id and its files. A capture that
is in the storage already is `present` and is not copied again.

Every file is checked against the checksums of the package before the capture appears in the
storage; a package that is damaged, or that has links or paths leading out of it, is refused
and leaves nothing behind. Checksums show damage, not who made the package: read the project
file of a package that somebody else gave you before you run it. If such a project has a schedule, it
is paused until [`maruvan schedule resume`](#maruvan-schedule-pause) (since 0.5).

Secrets in the addresses of a project are `<masked>` in its packages, so a project made from
one may need them back; the command warns then. Running your own project file does it: it is
the same project.

An [incremental capture](#only-what-changed) is imported alone too. The command names the capture that
it needs and that is not here: until you import that one, what did not change is listed without its
content.

Each package is imported or refused on its own. The exit code is 0 when all are in the
storage, the common one when all failures share it, otherwise 1: 5 for a damaged package or
a file that is not one, 6 when another project has the name (rename it with
[`maruvan project rename`](#maruvan-project-rename)), the storage has another capture with
the same id or the project runs now, 2 for a path without packages or too little disk space.

### Web archives

A WARC or WACZ file, or a folder with them, becomes a new project with a capture, made by the
strategy [`import.warc`](strategies.md#importwarc). Each path is a project of its own, and a folder is one
capture. In a folder with packages of Maruvan only these are imported. The project is named after the file. When
the storage has a project with this name, nothing is changed, and the exit code is 6: `maruvan run NAME` imports
the file of that project once more. Exit code 3 when a part of the archive could not be read, 5 when a
checksum in it is wrong or it has no records.

An import that was interrupted goes on with `maruvan run NAME`. See
[Web archives](../guides/local-imports.md#web-archives-importwarc) in the guide.

### Mirrors of websites

A folder that HTTrack or wget wrote becomes a new project with a capture of its files, made by the strategy
[`import.mirror`](strategies.md#importmirror). A mirror of HTTrack is known by its `hts-cache/` or `hts-log.txt`; a folder that has several
of them gives a project for each. A mirror of wget is known only by names: all folders in it are named as sites and there are pages in them, or
it is named so itself. WARC files beside these folders come first.

The project is named after the site. What HTTrack could not save is in the `warnings` and does not change the exit code. Exit code 6 when
the storage has a project with this name already. See
[the guide](../guides/local-imports.md#mirrors-of-httrack-and-wget-importmirror).

### Telegram exports

A folder that Telegram Desktop exported in the format JSON, or a ZIP file with it, becomes a new project with a capture for each chat, made by the
strategy [`import.telegram_desktop`](strategies.md#importtelegram_desktop). An export of one chat needs no option.

The export of a whole account needs `--chat` or `--all-chats`. Without them nothing is imported: the
command lists the chats with their numbers and ends with exit code 2. The same code is for a name that no chat or several
chats have, and for an export that has only HTML.

The project is named after the chat; when two chats of one export have the same title, the number is added to the second name. When the
storage has a project with this name already, the exit code is 6, as with web archives. Exit code 3 when a file that a message
names is not in the folder, or a part of `result.json` could not be read. See
[Telegram](../guides/local-imports.md#telegram-importtelegram_desktop) in the guide.

### Output of wparc and ydiskarc

A folder that wparc or ydiskarc wrote becomes a new project with a capture, made by the strategy
[`import.wparc`](strategies.md#importwparc) or [`import.ydiskarc`](strategies.md#importydiskarc). It is known by what is in
it, not by its name. A folder that has several of them gives a project for each. Capture packages in a folder come first:
when there are any, only they are imported.

The project is named after the site, or after the folder or file of Yandex Disk; when two have the same name, the second
gets a number. Exit code 2 when an output of wparc does not say which site it is of, 3 when the lists name something that the
folder does not have, 5 when a file does not match the checksum of Yandex Disk, 6 when the storage has a project with this name already. See
[the guide](../guides/local-imports.md#output-of-wparc-and-ydiskarc-importwparc-importydiskarc).

## maruvan cite

Print citation lines for captures: the source address, the capture date (when it started),
the capture id and the SHA-256 of the capture's manifest `maruvan.json`, so a reader can
check that the package they get is the one cited (FR-CLI-10).

```bash
maruvan cite example-org
maruvan cite cap_01JDX0A1B2C3D4E5F6G7H8J9KM --format bibtex
maruvan cite example-org example-news --format csl-json > sources.json
maruvan cite --collection my-article
```

| Argument or option | Meaning |
|---|---|
| `CAPTURE...` | Capture ids, project names (their latest capture) or paths. Without them, `--collection` cites the latest capture of every project of the collection |
| `--format FORMAT` | `text` (one line per capture, the default), `bibtex` (`@misc` entries keyed by the capture id, with `url` and `urldate` for biblatex) or `csl-json` (one array for Zotero, Pandoc and other reference managers) |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `citations`: for each capture `capture_id`, `project`, `path`, `title`, `url`, `captured_at`, `status`, `manifest_sha256` and all three formats (`text`, `bibtex`, `csl`). `missing`: the projects of the collection without a finished capture (`project`, `url`) |

A text line looks like this:

```text
Example Blog. https://example.org/. Archived by Regional Blogs Project on 2026-11-27 10:00 UTC with Maruvan 0.1.0. Capture cap_01JDX0A1B2C3D4E5F6G7H8J9KM, maruvan.json sha256 b8d36efbf194….
```

The title is the project title. "Archived by" names the operator of the manifest, when
there is one. A capture that is not complete says `(partial capture)` or
`(failed capture)`. A local import has no address. In CSL-JSON, the capture date is
`accessed`, the operator is `archive` and the capture id is `archive_location`. Only
finished captures are cited. An imported [web archive](#web-archives) says when it was recorded: "Recorded
2019-05-04 to 2020-06-01, imported on …"; the last day is `urldate` and `accessed` then (since 0.7). When a project of a cited collection has none yet, the command
names it on stderr and exits with code 3.

## maruvan annotations add

Write an annotation to a project, a capture or an entity: a remark, a doubt, a decision. New
in 0.2 (FR-STO-15). A finished capture is never changed, so
annotations are kept beside it, in the [catalog](storage-and-environment.md#layout) of the
storage.

```bash
maruvan annotations add example-org "The forum was closed two days after this capture."
maruvan annotations add cap_01JDX0A1B2C3D4E5F6G7H8J9KM "Images are missing" --tag to-check
maruvan annotations add ent_01JDX0A1B2C3D4E5F6G7H8J9KN "Edited later" --author "A. Researcher"
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | A project by name or id (`prj_...`), a capture by id (`cap_...`) or folder, or an entity by the id (`ent_...`) that [`maruvan search`](#maruvan-search) shows. A project name means the project, not its latest capture |
| `TEXT` | The text |
| `--tag TAG` | A tag; repeatable |
| `--author NAME` | Who wrote it. Maruvan does not fill it in by itself |
| `--capture CAPTURE` | For an entity: the capture to read it from; by default the latest one that holds it |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `exit_code`, `annotation`: as in `annotations list` |

An annotation keeps a copy of the title, the URL and, for an entity, its id on the platform,
so it can be read without the archive. Most strategies give the same post or file another
entity id in every capture: the annotation belongs to the capture it was written for.

Annotations stay when their capture or project is deleted, and `maruvan reindex` leaves them
alone. The [daily backup](storage-and-environment.md#layout) of the catalog covers them. In a
storage that cannot be written they are refused with exit code 8, because its catalog is in a
cache that may be cleared.

## maruvan annotations list

List annotations, the oldest first. [`maruvan captures show`](#maruvan-captures-show) also
prints those of a capture. New in 0.2.

```bash
maruvan annotations list
maruvan annotations list example-org --tag to-check
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | Only those of a project, with its captures and entities, of a capture, with its entities, or of an entity. An id also finds the annotations of something that was deleted |
| `--tag TAG` | Only those with this tag |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `annotations`: each with `id`, `target` (`kind`, `id`, `project_id`, `project_name`, `capture_id`, `title`, `url`, `native_id`), `text`, `tags`, `author`, `created_at`, `updated_at` and `in_storage`, false when the target is in the trash or was deleted |

## maruvan annotations edit

Change the text or the tags of an annotation. New in 0.2.

```bash
maruvan annotations edit ann_01JDX0A1B2C3D4E5F6G7H8J9KP "Two images are missing."
maruvan annotations edit ann_01JDX0A1B2C3D4E5F6G7H8J9KP --tag checked
```

| Argument or option | Meaning |
|---|---|
| `ANNOTATION` | Annotation id (`ann_...`) |
| `TEXT` | The new text; without it the old one stays |
| `--tag TAG` | The new tags, in place of all the old ones; repeatable |
| `--no-tags` | Take all tags off |
| `--storage DIR` | The storage |
| `--json` | `exit_code`, `annotation` |

## maruvan annotations delete

Delete annotations for good: they do not go to the trash. New in 0.2.

```bash
maruvan annotations delete ann_01JDX0A1B2C3D4E5F6G7H8J9KP
```

| Argument or option | Meaning |
|---|---|
| `ANNOTATION...` | Annotation ids |
| `--yes` | Delete without asking, after reading them |
| `--storage DIR` | The storage |
| `--json` | `exit_code`, `deleted`: the ids |

In a terminal the command shows the annotations and asks. Without a terminal, or with
`--json`, it stops with exit code 2 and the list until `--yes` is given.

## maruvan annotations export

Write annotations to a JSON file of their own, to share or to keep beside exported captures.
New in 0.2.

```bash
maruvan annotations export example-org -o example-org-annotations.json
```

| Argument or option | Meaning |
|---|---|
| `TARGET` | Only those of a project, capture or entity, as in `annotations list`; all by default |
| `-o`, `--output FILE` | The file; `annotations-<time>.json` in the current folder by default. A path inside a capture is refused |
| `--tag TAG` | Only those with this tag |
| `--storage DIR`, `--collection NAME` | Where to look |
| `--json` | `exit_code`, `path`, `annotations`: how many |

The file follows the
[`annotations` schema](../../schemas/src/maruvan_schemas/json/annotations-1.0.schema.json).
Exports of captures do not contain annotations. Maruvan does not read the file back yet.

## maruvan search

Search the normalized entities of the captures: posts, messages, pages, files, mail. New in 0.2.
Before each search the command brings the search index
in the storage up to date with the finished captures: it adds new ones and drops deleted
ones, so the first search after a large capture takes longer.

```bash
maruvan search "архив сайтов"
maruvan search 'маяк -остров' --project lighthouse-channel --json
maruvan search 'storm author:Keeper -type:comment' --since 2025-01-01 --facets
```

| Argument or option | Meaning |
|---|---|
| `QUERY` | Words to find, all of them; `"an exact phrase"`; `-word` to exclude; `a OR b`; `word*` for a prefix; the [fields](#fields-of-a-query) `author:`, `site:` and `type:`. Put `--` before a query that starts with `-` |
| `--project NAME` | Only this project |
| `--collection NAME` | Only this collection |
| `--kind KIND` | Only this entity kind: `post`, `message`, `page`, `file` and the other kinds of the [entity schema](../../schemas/src/maruvan_schemas/json/entity-1.0.schema.json) |
| `--platform NAME` | Only from this platform, such as `telegram` or `wordpress`. Since 0.4 |
| `--since DAY`, `--until DAY` | Only from this day on, or up to it, such as `2026-03-01`, by the clock of this computer. What has no date is left out. Since 0.4 |
| `--capture CAPTURE` | Only this capture: id, path or project name (its latest capture) |
| `--sort ORDER` | `relevance` (default), `newest` or `oldest`. Since 0.4 |
| `--facets` | Also count the results by collection, project, kind, platform, type of file, author and year. Since 0.4 |
| `--limit N` | Results per page, 20 by default, at most 100 |
| `--cursor CURSOR` | `next_cursor` of the previous page: the next page. The next pages read the index of the first one; when a capture of the searched project, collection or storage was added or removed meanwhile, or the index was rebuilt with `maruvan reindex`, the command exits with code 2: search again without `--cursor` |
| `--storage DIR` | Where to look |
| `--json` | `query`, `total`, `results`, `next_cursor`, `index`, and `facets` with `--facets` |

Words match in their other forms: Russian and English words are reduced to their stems
(Snowball), so `архивы` finds `архив`, and `crawlers` finds `crawler`. Letter case and
`ё`/`е` do not matter. A phrase in quotes matches the words as written, in that order,
within the title, the text or the author's name.
The title weighs more than the text; the author's name is searched too.

### Text of documents

New in 0.4.

Saved PDF, DOCX, ODT, text and Markdown files are found by what is in them, not only by their names.
A result in a PDF has the page with the most of the words: `page` in `--json`, `page 12` in the
terminal.

- A new capture is found at once by the names of its files. Their text comes after that: every search
  reads new documents for up to 10 seconds and says how many are left (`index.unread_documents`).
  [`maruvan reindex`](#maruvan-reindex) reads all of them, and so does `maruvan serve` while it runs.
  A PDF takes about a second for 90 pages.
- A file that is in many captures is read once.
- Up to 5 million characters of a document are searched, about 2,000 pages. A PDF gets a minute of
  processor time: a very long one is searched up to the page that was reached.
- A scan has no text, because nothing is recognized in pictures. A document with a password is not
  read either. Both are found by name.
- The documents of a website that `web.site.http` saved are found too, and so are files that a
  capture keeps only in WARC (`payload_policy: warc-only`): the text comes from the WARC record. Websites
  that an earlier version saved get their documents with
  [`maruvan normalize`](#maruvan-normalize), without a request to the site.
- Not read: tables, slides, books, old Word files (`.doc`), logs and programs. They are found by name.

Documents come from other people, so they are read in a process of their own with limits of time and
memory, and without the passwords of the environment.

### Fields of a query

New in 0.4.

| Field | Finds |
|---|---|
| `author:Smith`, `author:"Ann Smith"`, `author:Smi*` | What an author with this name wrote |
| `site:example.org` | Everything with an address on this site and its subdomains. The address of a page is an error |
| `type:message` | A kind of entity, as `--kind` |
| `type:pdf` | A type of file: `folder`, `image`, `video`, `audio`, `pdf`, `document`, `table`, `slides`, `text`, `archive`, `program`, `other` |
| `type:application/pdf`, `type:image/*` | A MIME type |

A field goes with words or alone, can be excluded and can stand next to `OR`:
`storm -type:comment`, `type:pdf OR type:document`. Results of fields alone have no best match, so
the newest come first.

### Facets

New in 0.4.

`--facets` says how many results there are of each value: `total` is the number of values and
`values` has up to 50 of them with their `count`, the largest first (years: the newest first). A facet
leaves out its own filter: with `--kind message` the facet `kind` still says how many files there
are.

### Results

Each result is one entity of a project, from the latest capture whose version of it
matches: `entity_id`, `capture_id`, `kind`, `platform`, `url`, `created_at`, `collection`,
`project`, `captures` (how many captures hold a matching version), `title`, `author`, a
`snippet` with the matches marked `**`, and `page` (since 0.4), the page of a PDF or
`null`. `index` tells what the update of the index did:
`captures` indexed in all, `added`, `removed`, `entities` added, `busy` (another process
was updating the index, so this search used it as it was) and `errors` (captures whose
entities file could not be read: a damaged file is reported once, a capture that could not
be read for another reason, such as a network drive or a lock, is tried again by the next
search) and `unread_documents` (since 0.4). Exit code 2 for an empty query, a query of excluded
words only, an unknown kind, a project or capture that is not found, or a storage folder
that does not exist (the command never creates one).

The index lives in the `search/` folder of the storage and can be deleted at any time: the
next search builds it again. A storage that cannot be written keeps its index in the user
cache. An index made by a newer Maruvan is left alone: the command exits with code 4 and
asks to update Maruvan or delete the folder. So is an index under a Python whose SQLite has
no full-text search (FTS5): code 4, and the index stays for a Python that has it. An index
whose full-text table this SQLite cannot open (made by a newer SQLite) is built again. See
[Storage and environment](storage-and-environment.md#layout).

## maruvan reindex

Build the catalog and the search index of the storage again from its folders. New in 0.2.
The catalog `maruvan.db` lists the projects and captures
again from the project files and packages; its history of jobs and the annotations stay,
and captures find their jobs again. Every search brings the index up to date by itself, so this is rarely
needed: use it when the catalog or the results seem wrong, after a capture was changed by
hand (its `maruvan.json` kept its time) or to read again captures whose damaged entities
file was fixed. The captures are not changed.

It also reads all [documents](#text-of-documents) that no search has read yet, and tries those again that
could not be read (since 0.4). In a storage with many books this takes long. Ctrl+C is safe: what
was read stays.

The [history](storage-and-environment.md#history-of-a-project) of every project is built again too
(since 0.5), which reads the entities of all its captures. A project with a million messages takes
about 15 seconds for each full capture.

```bash
maruvan reindex
maruvan reindex --search-only --json
```

| Option | Meaning |
|---|---|
| `--search-only` | Only the search index, not the catalog and the history of projects |
| `--storage DIR` | The storage |
| `--json` | `exit_code`; `catalog`: its `path`, `projects`, `captures` and `errors` (folders it could not read, each with `path` and `error`); `history` (since 0.5): `projects`, `captures` and the same `errors` for captures that could not be compared; `search`: the `path` of the index, `captures`, `added`, `removed`, `entities`, `busy` and `errors`, as `index` of [`maruvan search`](#maruvan-search), and `documents` (since 0.4): how many are `read`, `empty` (no text, such as a scan), `failed` and `unread` |

The index in use is rebuilt in place: the one in the `search/` folder of the storage, or
its copy in the user cache for a storage that cannot be written. The rebuild is one
transaction: searches running meanwhile, in this or another process, keep reading the old
index until the new one is complete, and an interrupted rebuild (Ctrl+C) leaves the old
index. A capture that finishes meanwhile is added by the first search after the rebuild;
until then a search (or the MCP tools `search` and `get_entity`) that finds such a capture
waits up to 10 seconds for the rebuild, then uses the old index and reports `busy`. The
rebuild needs free disk space of about the size of the index (`search/index.sqlite`)
beside the old one: the new index is written to the SQLite write-ahead log
(`index.sqlite-wal`) before it replaces the old. A progress line on stderr names the
capture being read.

Exit codes: 0 when every project and capture was read; 3 when some could not be read
(listed in `errors` of `catalog` or `search`; the others are listed and indexed); 8 when
the catalog cannot be opened (made by a newer Maruvan, locked by another process for more
than 30 seconds); 6 when another process was updating the
index and did not finish within 10 seconds (nothing was changed); 1 when the disk has no
room for the new index (the index is left as it was); 2 for a storage folder that does not exist;
4 as in `maruvan search` for an index made by a newer Maruvan, or when the SQLite of this
Python lacks full-text search (the index is left for one that has it).

## maruvan plugins list

List the installed plugins: strategies, detectors, normalizers and crawl hooks of Python
packages, built-in ones included. New in 0.2.

```bash
maruvan plugins list
maruvan plugins list --json
```

For each plugin: its group, name, package with version, author, license and address, the
plugin API it is written for, and for a strategy its `id`, version, `requires` and
`permissions` (`network`, `browser`, `docker`, `credentials:KIND`, FR-PLG-03). A normalizer
has its `id`, version and `handles`, the strategies whose captures it reads. A plugin
written for a plugin API this Maruvan does not support, or one that fails to load, is
disabled and listed with the reason (FR-PLG-02):

```text
disabled   strategy example.forum (maruvan-forum): written for plugin API 0.9, newer than the 0.2 of this Maruvan: update maruvan
```

| Option | Meaning |
|---|---|
| `--json` | `plugin_api`, `plugin_api_oldest`, `plugins` (`group`, `name`, `distribution` with `name`, `version`, `author`, `license`, `url`, `plugin_api`; for strategies also `id`, `version`, `requires`, `permissions`; for normalizers `id`, `version`, `handles`) and `disabled` (`group`, `name`, `distribution`, `reason`) |

A strategy gets only the kinds of credentials its `permissions` declare: `maruvan run` of a
project that lists other kinds for it stops with exit code 2 (FR-PLG-04). Installing and
removing plugins from Maruvan (`plugins install`, `plugins remove`) is **Planned**.

## maruvan tools install

Install Python tools into the managed tools folder, and download the images of tools that run in a
container (since 0.7). New in 0.2 (FR-TOOL-03, FR-TOOL-06, FR-TOOL-09).

```bash
maruvan tools install wparc
```

| Argument or option | Meaning |
|---|---|
| `NAME...` | Tools to install, such as `wparc` or `yt-dlp` |
| `--yes` | Install without asking |
| `--json` | `installed` (each with `tool`, `distribution`, `version`, `path`, `executable`, `bytes`) and `up_to_date`; without `--yes`, exit code 2 with `message` and `plans` (`version`, `with`, `path`, `size`). A tool in a container also has `image` and `engine` |

Each Python tool gets an environment of its own, `<tools folder>/<tool>/<version>/`, made by
[uv](https://docs.astral.sh/uv/) from the version Maruvan pins (the `pinned` of
`tools status --json`), so it is isolated from Maruvan and from the other tools; Maruvan then
finds it there before `PATH`. yt-dlp is different (since 0.7, FR-TOOL-04): video sites change often, so you
get its newest version, which Maruvan asks PyPI for before it asks you. Without an answer, or when
this Maruvan does not support that version, it is the pinned one, and `note` says why. Nothing is installed without your yes: in a terminal the command
names each version, where it goes and about how large it is, and asks. Without a terminal, or
with `--json`, it installs nothing and exits with code 2 until you run it again with `--yes`.
A tool that is already installed this way is left as it is. A package that a tool needs but does
not declare is installed with it and named in `with`, such as `tqdm` for `ydiskarc` 1.1.0; an
environment without it is made again.

`browsertrix-crawler` runs in a container (since 0.7). The command asks Docker or Podman to download its image, which
is named by its checksum, and shows the license, the size and the engine in the question. The managed folder gets only a note of
it. Docker or Podman has to be installed and to run, otherwise the exit code is 4.

Other tools are not installed: `tools status --json` shows `installable`. A tool of the
operating system, such as `readpst` or `ffmpeg`, is refused with exit code 2 and its install hint. Without
uv on `PATH` (or `MARUVAN_UV`), the exit code is 4; a failed install leaves nothing behind and
exits with code 1.

## maruvan tools update

Install the pinned version of tools into the managed folder, and remove the other versions
Maruvan installed there (FR-TOOL-03).

```bash
maruvan tools update --yes
```

| Argument or option | Meaning |
|---|---|
| `NAME...` | Tools to update; by default those Maruvan installed |
| `--yes`, `--json` | As in `tools install` |

It asks as `tools install` does. Of yt-dlp it installs the newest version; when PyPI does not answer, the exit
code is 8 and nothing changes. For a tool in a container it downloads the image of this Maruvan and removes the
older one that Maruvan downloaded. Versions put into the managed folder by hand, and tools on
`PATH`, are left as they are.

## maruvan tools status

Show the external tools that strategies run as separate programs (such as `readpst`,
`wparc`, `yt-dlp`): whether each one is installed, its version and source, its license,
how to install it and which strategies use it.

```bash
maruvan tools status
```

```bash
maruvan tools status readpst --json
```

| Argument or option | Meaning |
|---|---|
| `NAME` | One tool; all tools by default |
| `--json` | Machine-readable output, with the managed tools folder in `tools_dir` |

Tools are looked up in the managed tools folder (see
[Storage and environment](storage-and-environment.md#tools-folder)), then on `PATH`. For a tool in a container, such as
`browsertrix-crawler`, Maruvan asks Docker or Podman whether the image is there: `source` is `container`, and `engine` says
which of them it is (since 0.7).
Maruvan never installs a tool by itself: [`maruvan tools install`](#maruvan-tools-install)
installs a Python tool when you ask. A yt-dlp older than 60 days is usable and has a message about it. With `NAME` of a tool that is not usable, the exit
code is 4. A strategy whose required tool is missing does not start: `maruvan run` exits
with code 4 and the install hint.

## maruvan mcp

Run the MCP server for AI agents. Over stdio, an MCP client such as Claude Code starts the
command and talks to it on stdin and stdout; over HTTP, the server listens on a loopback
address until Ctrl+C and every request needs the token of the run. New in 0.2;
needs
the `mcp` extra (`uv tool install "maruvan[mcp]>=0.2"`; in a checkout, `uv sync` installs
it). Tools,
confirmation of captures and jobs: [MCP server](mcp.md).

```bash
maruvan mcp --storage ~/archive
```

```bash
maruvan mcp --transport http --port 6786 --storage ~/archive
```

| Option | Meaning |
|---|---|
| `--storage DIR` | Storage root (or `MARUVAN_STORAGE`) |
| `--read-only` | Only the tools that read |
| `--max-jobs N` | Captures that run at the same time (default 2), under one limit with `maruvan worker` |
| `--require-elicitation` | Start a capture only after the user answers the server's own question; refuse in a client without elicitation |
| `--transport stdio\|http` | `stdio` (default) or `http` on a local address; see [MCP over HTTP](mcp.md#over-http) |
| `--host ADDRESS` | `http`: loopback address, `127.0.0.1` (default) or `::1`; others exit with code 2 |
| `--port N` | `http`: port, default 6786; `0` picks a free one; a port in use exits with code 6 |
| `--token-file PATH` | `http`: file for the token of the run (mode 0600, removed on stop); default `mcp-http-PORT.token` in the user runtime folder |
| `--print-headers` | Print `{"Authorization": "Bearer TOKEN"}` of the HTTP server on `--port` (or of `--token-file`) and exit, for a client's headers helper; exit code 8 when it does not run |
| `--json` | Errors before the server starts as JSON; with `http`, one line with `url`, `token_file`, `headers_command` and `pid` when the server is ready |

Without the `mcp` extra the command exits with code 4 and the install hint.

## maruvan auth login

Log in to a site in a visible browser with a separate profile, or to Telegram. You type the
password or the code yourself; Maruvan never sees the password of a site. The browser login
waits until you close the browser window.

```bash
maruvan auth login browser --label work --url https://example.org/login
```

```bash
maruvan auth login telegram --label main
```

| Argument or option | Meaning |
|---|---|
| `KIND` | What to log in to: `browser` or `telegram` |
| `--label NAME` | Name; projects refer to it as `browser_profile:NAME` or `telegram:NAME` (default `main`) |
| `--url URL` | Page to open, such as the login page |
| `--browser auto\|chrome\|msedge\|chromium` | Which browser to use (default `auto`: Chrome, then Edge, then Chromium for Playwright) |
| `--timeout SECONDS` | Close the browser after this time; `0` means no limit (default 1800) |
| `--strategy ID` | Keep the login to this strategy; repeat for several. By default any strategy that can use this kind (since 0.2) |
| `--json` | Machine-readable output |

The browser login needs browser support: see
[Installation](../getting-started/installation.md#optional-browser-recording).

`telegram` needs the [Telegram library](../getting-started/installation.md#optional-telegram-with-an-account)
and a terminal. It prompts for `api_id` and `api_hash` (or reads `MARUVAN_TG_API_ID` and
`MARUVAN_TG_API_HASH`), the phone number, the login code and the two-step verification
password; none of them is an argument. Without a terminal it exits with code 2; a wrong code
or password exits with code 4 and saves nothing. See
[Telegram](../guides/telegram.md#with-your-account-telegramchannelmtproto).

## maruvan auth add

Add an application password or an API key with the sites it may be sent to, a TLS client
certificate, or the cookies of a login. A secret is typed at the terminal and kept in the
keyring of the system.

```bash
maruvan auth add client_cert --label portal --cert portal.pem --key portal.key --host portal.example.org
```

```bash
maruvan auth add app_password --label blog --host blog.example.org
```

```bash
maruvan auth add cookies --label forum --file cookies.txt --host forum.example.org
```

| Argument or option | Meaning |
|---|---|
| `KIND` | What to add: `app_password`, `api_key`, `client_cert` or `cookies` (since 0.2) |
| `--label NAME` | Name; projects refer to it as `KIND:NAME` (default `main`) |
| `--cert FILE` | PEM certificate, with the chain if needed |
| `--key FILE` | PEM private key, unless it is in the `--cert` file |
| `--file FILE` | `cookies`: a `cookies.txt` file in the Netscape format, exported from a browser (since 0.2) |
| `--host HOST` | A site it may be sent to, or `*.example.org` for all subdomains; repeat for several. Required |
| `--strategy ID` | Keep it to this strategy; repeat for several. By default any strategy that can use this kind (since 0.2) |
| `--replace` | Replace an existing one with this name |
| `--secret-stdin` | Read the secret from stdin, as one line, instead of asking: `LOGIN:PASSWORD`, the key or the passphrase (since 0.2) |
| `--no-keyring` | Do not keep the secret in the keyring, and delete one kept there earlier (since 0.2) |
| `--json` | Machine-readable output; `app_password` and `api_key` do not ask for the secret then |

`app_password` and `api_key` (since 0.2, FR-AUTH-02, FR-AUTH-11) ask for the
secret at the terminal, without showing it, and keep it in the
[keyring of the system](../guides/logins-and-certificates.md#the-keyring-of-your-system).
Without a terminal, with Enter instead of the secret, or on a computer without a keyring, only
the sites are saved, and each run needs `MARUVAN_CRED_<NAME>`. That variable wins over the
keyring. In the `--json` document `secret_in` is `keyring` or `environment`.

Until the command names a site, a run that needs the secret exits with code 4 and prints the
command; a project that would send it to another site exits with code 4 too. With `--replace`
and no new secret, the one in the keyring stays; a site it was not for has to be confirmed at
the terminal (exit code 2 without one). See
[Where a secret may go](../guides/logins-and-certificates.md#where-a-secret-may-go).

A certificate and its key are copied into a folder only your OS user can open. The passphrase
of an encrypted key is asked for, checked and kept in the keyring; with `--no-keyring` it is
only checked. If `MARUVAN_CRED_<NAME>` is set, the command takes the passphrase from there and
does not save it.

`cookies` (since 0.2, FR-AUTH-12) copies the cookies that go to the `--host`
sites into such a folder and leaves the rest of the file out. The command never prints a cookie.
In the `--json` document `cookies` is the number of cookies that are still valid, `expired` of
those that are not, `ignored` of those of other sites, and `unreadable_lines` lists the lines
that are not cookies. A file without cookies for the sites, or with expired ones only, is
refused (exit code 2). See
[Cookies from your browser](../guides/logins-and-certificates.md#cookies-from-your-browser).

## maruvan auth list

List the credentials of this computer — browser profiles, client certificates, Telegram
sessions, imported cookies, application passwords and API keys — with their sites and where a secret is, never
the secret.

```bash
maruvan auth list
```

| Option | Meaning |
|---|---|
| `--json` | Machine-readable output |

## maruvan auth logout

Delete a browser profile with its login, a client certificate or imported cookies from this
computer. The session on the site itself is not ended: log out on the site first if that
matters. A Telegram session is ended on Telegram's side, then deleted. `app_password:NAME` and
`api_key:NAME` are deleted with their sites, and what is in the keyring of the system is
deleted there. If the keyring is locked, nothing is deleted and the exit code is 4.

```bash
maruvan auth logout browser_profile:work
```

| Argument or option | Meaning |
|---|---|
| `NAME` | `KIND:NAME` as `maruvan auth list` shows it, or a bare profile name |
| `--local-only` | Telegram: only delete the session here, when it was already ended in the app or Telegram cannot be reached |
| `--json` | Machine-readable output |

## maruvan templates list

List the templates for `maruvan project new --template`. Since 0.5 (FR-PRJ-11).

```bash
maruvan templates list
```

| Option | Meaning |
|---|---|
| `--json` | `folder` (where your own ones are) and `templates`: `name`, `title`, `description`, `for`, `scope`, `project` (the sections), `builtin`, `path`, `valid`, `problems` |

A template has what projects of one kind have in common: a schedule, limits, rights, a collection. Built in are:

| Template | For | Fills in |
|---|---|---|
| `telegram-daily` | Telegram channels and groups | A whole capture every day |
| `site-weekly` | Websites, blogs and wikis | Only what changed, every week |
| `folder-daily` | Cloud folders, FTP servers, buckets | Only what changed, every day |
| `page-daily` | One web page | A capture every day, and a notification when 5% of its words changed or it is gone |

Your own ones are files in the folder `templates` beside the
[settings file](storage-and-environment.md#the-settings-file); the format is in
[Project file](project-file.md#templates). One of yours replaces a built-in one of the same name. A file with
an error is listed with it and cannot be used.

## maruvan templates show

Print a template: a start for one of your own.

```bash
maruvan templates show site-weekly
```

| Argument or option | Meaning |
|---|---|
| `NAME` | A template, or a file with one |
| `--json` | The document of `templates list` for it, with `text` |

An unknown name is exit code 2, a template with an error 5.

## maruvan templates save

Make a template of your own from a project.

```bash
maruvan templates save news --from example-channel --title "News channels"
```

| Argument or option | Meaning |
|---|---|
| `NAME` | Name of the template: lowercase Latin letters, digits and hyphens |
| `--from PROJECT` | A project of the storage, or a project file |
| `--title TEXT`, `--description TEXT` | What it is called and what it is for |
| `--force` | Replace your template of this name |
| `--storage DIR`, `--collection NAME` | Where to look for the project |
| `--json` | The template, as in `templates list` |

It gets every section of the project but `id`, `name`, `title`, `description` and `target`, with the comments. Look into it
afterwards: options such as `seeds` or `include` may name the site of that project. An existing template without
`--force` is exit code 6. To delete a template, delete its file.

## Planned commands

The [technical specification](../02-technical-specification.md) (section 15.3, in Russian)
describes more commands. They are not built yet; see the [roadmap](../roadmap.md).
