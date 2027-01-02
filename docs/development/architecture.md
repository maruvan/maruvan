# Architecture

[Русская версия](../ru/development/architecture.md)

Maruvan is a Python monorepo managed as a [uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/).
One core library serves every form of the product: the command line, the agent
integrations and the local server of the interface are thin layers over the same core ([ADR-0010](../adr/0010-cli-and-repository.md), [ADR-0015](../adr/0015-cli-first.md)).

## Packages

```mermaid
flowchart TB
    CLI["maruvan<br/>(packages/maruvan-cli)"] --> CORE["maruvan-core<br/>(packages/maruvan-core)"]
    CLI --> STR["maruvan-strategies<br/>(packages/maruvan-strategies)"]
    STR --> CORE
    CORE --> SCH["maruvan-schemas<br/>(schemas)"]
    CORE -. files for the browser .-> RPL["maruvan-replay<br/>(packages/maruvan-replay)"]
    PLG["third-party plugins"] -. entry points .-> CORE
    STR -. entry points .-> CORE
```

| Package | Folder | Responsibility |
|---|---|---|
| `maruvan-schemas` | `schemas/` | JSON Schemas of the public formats: project, manifest, entity, detection, event, describe. `maruvan_schemas.load(name)` returns a schema. |
| `maruvan-core` | `packages/maruvan-core/` | Data model, project format, detection, the runner, storage, the capture package, WARC and WACZ writing, the HTTP layer, credentials, events, the plugin API. No strategies and no CLI. |
| `maruvan-strategies` | `packages/maruvan-strategies/` | Built-in strategies and detectors, registered through entry points like any plugin. The optional `browser` extra adds Playwright for `web.page.browser` and `web.site.browser`. |
| `maruvan` | `packages/maruvan-cli/` | The `maruvan` command (Typer). A thin layer over the core: parses arguments, prints results and events, maps errors to exit codes. Its `mcp` module is the MCP server `maruvan mcp` with the optional `mcp` extra ([ADR-0028](../adr/0028-mcp-server.md)); it runs captures as `maruvan run` processes. Its `serve` module is the server of the interface (below). |
| `maruvan-replay` | `packages/maruvan-replay/` | ReplayWeb.page and its service worker, unmodified, under AGPL-3.0-or-later. No Python code: `maruvan_core.viewer` finds the folder and sends the files to the browser, nothing imports it. The `view` extra of `maruvan` installs it ([ADR-0038](../adr/0038-local-view.md)). |

The workspace root (`pyproject.toml`) is not published. `pip install .` from a checkout
installs all five packages.

Outside the packages, `integrations/agent/` holds the agent skill (`skill/`: `SKILL.md`,
references per kind of resource, examples) and its test requests (`evals/evals.yaml`). The
skill drives the CLI and reads strategies from `maruvan describe --json`;
`tests/test_agent_skill.py` keeps it in step with the CLI.

`ui/` has the sources of the pages of the interface (below). **Planned:** `desktop/` (0.8), see the
[roadmap](../roadmap.md).

## Modules of the core

All in `packages/maruvan-core/src/maruvan_core/`:

| Module | What it does |
|---|---|
| `project.py` | Safe YAML parsing of `project.yaml` with line positions, validation against the project schema and the strategy options schema, `${VAR}` substitution |
| `detect.py` | Detection: URL normalization, detectors with a shared request budget (`ProbeContext`), candidates and strategy assessments |
| `drafts.py` | Choosing a strategy from a detection (`choose`) and drafting `project.yaml` for `maruvan project new` |
| `runner.py` | `run_project`: the whole `maruvan run` flow (below) |
| `storage.py` | Storage layout (collections, projects, captures), project registration and the per-project lock |
| `package.py` | `PackageWriter`: the BagIt package, written into `.partial` and finalized with an atomic rename |
| `warc.py` | `WarcRecorder` (WARC 1.1, rotation, revisit records), secret masking of headers and URLs, `repair_warc` |
| `writing.py` | `WriteFailed`: a file of the capture cannot be written. The recorder, the session and the package remember the first failure, and the runner ends the run with it, whatever the strategy made of it |
| `web.py` | WACZ layout inside `data/web/`: SURT, CDXJ index, `pages.jsonl`, `datapackage.json` |
| `http.py` | `HttpSession` over httpx: retries, `Retry-After`, redirects, size limits, proxy, client certificates, cookies, host overrides, recording of every exchange to WARC |
| `context.py` | `JobContext`, the object a strategy receives |
| `credentials.py` | Browser profiles, client certificates, imported cookies, passwords and keys with their sites on this computer; `Credentials` resolves only the references a project lists |
| `addresses.py` | Which addresses are of this computer or of the network around it: a public site must not lead a crawl there |
| `cookies.py` | `cookies.txt` files and `LoginCookieJar`, which keeps the cookies of a login on their sites ([ADR-0035](../adr/0035-cookies-import.md), in Russian) |
| `secretstore.py` | Secrets of credentials in the keyring of the operating system, through the `keyring` library ([ADR-0034](../adr/0034-os-keyring.md), in Russian) |
| `events.py` | `Emitter` of progress and job events (schema `event`) |
| `describe.py` | The `maruvan describe --json` document |
| `registry.py` | Discovery of strategies, detectors, normalizers and crawl hooks from entry points |
| `plugin_api.py` | The plugin API: `Strategy`, `Detector`, `ResourceCandidate`, `Assessment`, `RunOutput`, `Normalizer`, `CrawlHook` |
| `languages.py`, `locales/` | The languages of the interface, the one of a locale, and the translations of texts that the core and the strategies have in English and Russian ([ADR-0048](../adr/0048-interface-languages.md), in Russian) |
| `package_import.py` | `maruvan import`: packages of another computer, checked and put into the project with their id |
| `dropped.py` | The copy of a file that was dropped on a page, in the folder of its project: `runner.py` deletes it when a capture has all of it ([ADR-0073](../adr/0073-dropped-files.md), in Russian) |
| `export.py` | Finding captures and exporting them as WACZ, BagIt ZIP, JSON Lines or CSV; personal data warnings |
| `normalize.py`, `rebuilt.py` | `maruvan normalize`: entities built again from the raw layer by a normalizer (`CaptureReader`), kept beside the package with their ids; every reader finds them through `rebuilt.entities_path` ([ADR-0036](../adr/0036-normalizers.md), in Russian) |
| `warcindex.py` | `WarcIndex`: the WARC records of a finished capture by URL, for normalizers |
| `search.py`, `query.py` | The search index `<storage>/search/index.sqlite` (SQLite FTS5): what a query means, the filters, the facets, the results ([ADR-0030](../adr/0030-search-index-fts5.md), [ADR-0045](../adr/0045-search-everywhere.md), in Russian). `file_types.py` says what a file is for people |
| `doctext.py` | The text of saved documents for the search: PDF with `pypdf`, DOCX, ODT and plain text, in a process of its own with limits of time and memory ([ADR-0046](../adr/0046-text-of-documents.md), in Russian) |
| `recorded.py` | The content of a saved file, wherever the package has it: a file, or only a WARC record (`place_of`, `Contents`), for the search and the file viewer ([ADR-0047](../adr/0047-documents-of-websites.md), in Russian) |
| `checked.py`, `history.py`, `previous.py` | What a capture checked besides what it saved (`checked.jsonl.gz`, `coverage.checked`), and the history of a project: what is new, changed and gone, found by comparing its captures ([ADR-0049](../adr/0049-versions-and-deletions.md), in Russian); `ctx.previous` gives a strategy what the captures before saw |
| `keep.py` | Which captures of a project stay by its rules, and why; the others go to the trash after a new capture ([ADR-0052](../adr/0052-retention.md), in Russian) |
| `compare.py`, `textdiff.py` | Two captures side by side for `maruvan captures diff`: the objects that differ come from the history, their two versions from the packages; `textdiff.py` finds the words that differ between two texts |
| `timeline.py` | A project at the time of a capture and the history of one object, for `maruvan captures state` and `maruvan captures history`; and how many objects it had at each capture, for `maruvan captures timeline` |
| `screenshots.py` | The pictures of pages that a browser took: the thumbnails for the viewer, and the screenshots of two captures for `compare.py` ([ADR-0071](../adr/0071-screenshots-and-timeline.md), in Russian) |
| `versions.py` | What the packages have of the versions that the history names: title, address, file, attachments; for `compare.py` and `timeline.py` |
| `view.py` | The static HTML view of a capture (`maruvan export --format html`): pages built from the entities, media copied with package paths, no scripts |
| `containers.py` | Docker and Podman through their command-line clients: which one runs, an image by its digest, a container that is started and stopped (FR-TOOL-06) |
| `tools.py` | External tools: `ToolSpec` from the `maruvan.tools` entry points, `find_tool` (managed folder, then `PATH`, version check), `Tool.run` without a shell with logs, progress and exit code mapping; `maruvan tools status` |
| `crawlstate.py` | Reading the crawl queue of a running or interrupted capture (`maruvan captures queue`) |
| `exitcodes.py`, `errors.py` | `ExitCode` and the exceptions that map to it (`UsageError`, `AccessDenied`, `ConflictError`, `Blocked`, `Unavailable`, `Unreachable`, `ConnectionLost`) |
| `ids.py`, `units.py`, `system.py`, `wal.py` | Prefixed ULIDs, sizes and durations, memory of the machine and of a process, the write-ahead log of shared SQLite files |

## The run flow

`maruvan run project.yaml` calls `run_project` in `runner.py`:

1. **Read and validate.** Parse the project file, validate it against the project schema
   and the options schema of its strategy, substitute `${VAR}`. Errors return exit code 5
   (`invalid`) with the line and field.
2. **Choose a strategy** when the project has none: run detection and `choose`. Several
   applicable strategies without `--policy` is exit code 2. The choice is written into the
   stored copy of the project.
3. **Prepare.** Validate the strategy options, resolve the listed credentials, decide which
   headers are masked ([ADR-0016](../adr/0016-cookie-masking.md)), build the `HttpSession`
   from the `network` section.
4. **Dry run.** With `--dry-run`, call `strategy.estimate` and return the plan. Nothing is
   written.
5. **Register.** Copy the project into the storage (`storage.py`), assign the project id,
   detect conflicts with a changed stored copy. `--no-register --output DIR` skips this.
6. **Lock and open a capture.** Take the project lock. Resume the latest `.partial` capture
   if it belongs to a resumable strategy with the same options and address, else start a new
   `PackageWriter` with `maruvan-resume.json`. A capture that differs only in its credentials
   stops the run.
7. **Run the strategy.** Build a `JobContext` (HTTP session, WARC `warcinfo` fields,
   events, credentials, `resume` flag) and await `strategy.run`. The strategy writes
   payload into the package and returns a `RunOutput`.
8. **On interruption** (Ctrl+C, SIGTERM, an unexpected error, a block by the source, a
   connection that broke off or a server that went away) a resumable strategy keeps
   the `.partial` capture for the next run; otherwise the capture is discarded. The CLI
   exits with 130 after Ctrl+C.
9. **Finalize.** Close the WARC recorder, write `data/normalized/entities.jsonl.gz` from
   `RunOutput.entities` (a list or a generator) and keep the rest of the `RunOutput` in
   `maruvan-resume.json`. Then build `maruvan.json`, write the tag files and checksums,
   rename `.partial` to the final folder and remove the state. A run that finds a `.partial`
   capture with a saved `RunOutput` does not run the strategy again: it only finalizes.
10. **Report.** Emit `finished` with the exit code: 0, 3 for a partial capture, or the code
    the strategy set.
11. **Compare.** The job is finished; `record_changes` adds the capture to the history of the
    project and writes the counts of changes into the catalog. An error here is a warning.

What ends up in the package: [the capture package](../concepts/capture-package.md).

## The server of the interface

`maruvan serve` ([ADR-0039](../adr/0039-local-server.md), in Russian) is
`packages/maruvan-cli/src/maruvan_cli/serve/`, on the standard library:

| Module | What it does |
|---|---|
| `__init__.py` | `Interface`: puts the parts together, runs the queue worker in a thread and starts it again after an error |
| `server.py` | HTTP: who may ask (`Host`, `Origin`, the token), the files of the pages, the page around a capture |
| `routes.py` | The table of paths, and the OpenAPI 3.1 document made from it |
| `api.py` | What the paths do, without HTTP: the same functions of the core as the commands |
| `models.py`, `failures.py` | Pydantic models of requests and answers; errors with a code and a message |
| `detections.py` | Detections in the background, with cancel |
| `uploads.py` | Files that are dropped on a page: lists of links, web archives and packages, one import at a time ([ADR-0073](../adr/0073-dropped-files.md)) |
| `events.py` | Server-Sent Events: looks at the catalog and tells the pages what changed |
| `views.py` | Open captures, each with an origin of its own ([ADR-0038](../adr/0038-local-view.md)) |
| `opened.py` | The captures that a viewer has open, and the server of their files, on an origin of its own ([ADR-0041](../adr/0041-feed-viewer.md)) |
| `feeds.py` | Channels open as feeds. The feed itself is `maruvan_core/feed.py` |
| `trees.py` | Folders and files as a file manager ([ADR-0042](../adr/0042-file-viewer.md)). The tree itself is `maruvan_core/files.py`, a Markdown document as data `maruvan_core/document.py` |
| `blogs.py` | The posts and pages of a site from its CMS ([ADR-0043](../adr/0043-post-viewer.md)). The posts themselves are `maruvan_core/posts.py`; the media library is `trees.py` |
| `clips.py` | The videos of a channel, a playlist or a page ([ADR-0072](../adr/0072-video-viewer.md)). The videos themselves are `maruvan_core/videos.py`, their subtitles `maruvan_core/subtitles.py`; `maruvan_core/commented.py` has the comments, for the posts too |
| `packages.py` | The files of a package, its job log and the records of its WARC files ([ADR-0044](../adr/0044-package-inspector.md)). The files are `maruvan_core/package_files.py`, the records `maruvan_core/records.py` |
| `differences.py` | Two captures side by side: the document of `maruvan_core/compare.py` for a page, with the beginning of a long text ([ADR-0049](../adr/0049-versions-and-deletions.md)) |
| `histories.py` | What the captures of a project together say: the marks of what a viewer shows, the history of an object, and the state at the time of a capture, all from `maruvan_core/timeline.py` |
| `searches.py` | The search over the whole storage, and the thread that keeps its index up to date and reads the documents ([ADR-0045](../adr/0045-search-everywhere.md), [ADR-0046](../adr/0046-text-of-documents.md)) |

To add a path, add its models, a method of `Api` and a line of `ROUTES`. The description and
the tests of it follow. Then run `scripts/gen_api_types.py`, which writes the types of the pages.

### The pages

The pages are React and TypeScript in `ui/`
([ADR-0040](../adr/0040-interface-pages.md), in Russian). The built files are in the
repository, in `serve/ui/`, so that nobody needs Node.js to install Maruvan.

| Path in `ui/src/` | What it holds |
|---|---|
| `screens/` | The five screens: `Save.tsx` and `Choice.tsx`, `Jobs.tsx`, `Library.tsx`, `Search.tsx`, `Project.tsx`; and the viewers: `Feed.tsx` of a channel, `Files.tsx` of folders and files, `Changes.tsx` of what differs between two captures, `Gone.tsx` of what a project did not have any more, `Posts.tsx` of a site from its CMS, `Videos.tsx` of videos, `Package.tsx` of the job log and the WARC records of a package |
| `components/` | What several screens use: tabs, dialogs, messages, the form of options, a job; for viewers a long list (`stream.tsx`), the fields of a filter, the preview of a file, a calendar and media, comments (`comments.tsx`), the player of a video with its subtitles (`player.tsx`); the quick command (`quick.tsx`); the marks and the history of an object (`versions.tsx`) and the words that differ (`differences.tsx`) |
| `api/` | `schema.ts` (generated), requests, the event stream and what an event makes stale |
| `locales/` | All texts, a file for each language: `en.json`, `ru.json`, `hy.json`, `fr.json`, `de.json` |
| `session.ts`, `router.tsx`, `i18n.ts`, `format.ts` | The token, the addresses, the language, numbers and dates |

To change them you need Node.js 24 or newer:

```bash
cd ui && npm ci --ignore-scripts
```

```bash
cd ui && npm run check && npm test && npm run build
```

Commit the result of the build together with the sources: a test compares them. `npm run watch`
builds after every change; reload the page of a running `maruvan serve` to see it. A new npm
package goes to every user with the pages, so it needs a license of the allow-list and a good
reason.

The plain view of a capture, which the interface also shows, is made by `view.py` of the core; its
Russian texts are in `view_texts.py`.

## Detection flow

`maruvan detect URL` and `maruvan project new URL` call `detect` in `detect.py`:

1. Normalize the input.
2. Check availability with one GET (HTTP and HTTPS links).
3. Ask every detector `match_url` (no network); probe the specific detectors first, in
   order of score and priority, then the generic ones as a fallback.
4. Deduplicate candidates and ask every strategy that declares a matching resource type to
   `assess` each candidate; order them by score, recommend the best one, add the time of
   the estimate and the pros and cons in the language of the caller (`language`).

The result is a document of the `detection` schema.

## Extension points

Plugins are Python distributions with entry points. The core discovers them with
`importlib.metadata`; a plugin that fails to load is skipped with a warning and does not
break the CLI.

| Entry point group | Provides | Built-in examples |
|---|---|---|
| `maruvan.strategies` | Strategy classes | `file.http`, `web.site.http`, `wiki.mediawiki.api`, … |
| `maruvan.detectors` | Detector classes | `file`, `wordpress`, `wiki`, `telegram`, `web`, … |
| `maruvan.normalizers` | Normalizer classes, which build entities from the raw layer (`maruvan normalize`) | `web_site`, `wiki`, `telegram_preview`, `telegram_mtproto`, `wordpress`, `file_http`, `ftp`, `s3`, `nextcloud`, `yandex_disk`, `gdrive`, `web_page`, `takeout`, `mail` |
| `maruvan.ignore_sets` | Named URL pattern sets for `web.site.http` (`ignore_sets` option) | Built in as YAML files in `maruvan_strategies/ignore_sets/` |
| `maruvan.crawl_profiles` | Crawl profiles of content management systems for `web.site.http` and `web.site.browser` (`crawl_profile` option) | Built in as YAML files in `maruvan_strategies/cms/profiles/` |
| `maruvan.crawl_hooks` | `CrawlHook` subclasses for `web.site.http` (`hooks` option) | — |
| `maruvan.tools` | `ToolSpec` objects of external tools that strategies run as separate programs | `readpst`, `wparc`, `ydiskarc` in `maruvan_strategies/external_tools.py` |

The plugin API version is `0.3` (`PLUGIN_API_VERSION`); plugins written for `0.1`
(`OLDEST_PLUGIN_API`) to `0.3` load, the others are disabled with the reason
(`registry.py`, FR-PLG-02). It is not stable until 1.0.
How to write a strategy: [writing a strategy](writing-a-strategy.md).

## Output and events

The core never prints. It reports through events:

- `Emitter` in `events.py` builds events (`progress`, `warning`, `error`, `wait`,
  `blocked`, `awaiting_input`, `state`, `log`, `finished`) and passes them to a sink.
- Core code and strategies emit `log` events for messages: `info` for milestones, `debug`
  for details.
- The CLI chooses the sink. `console.py` renders events for people on **stderr**: a
  progress line, warnings, the storage path and the result; `-v`, `-q` and `--debug`
  change the detail. `--progress json` writes events as JSON lines instead.
- **stdout** carries only results: `--json` documents, plans of `--dry-run`, project YAML
  from `maruvan project new` without `-o`.

Event fields and exit codes: [machine interface](../reference/machine-interface.md).

## Design documents

The target architecture, beyond what is built, is described in Russian in the
[technical specification](../02-technical-specification.md) (sections 4 and 16) and in the
[ADRs](../adr/README.md).
