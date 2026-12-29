# Maruvan — instructions for coding agents

Maruvan archives websites, Telegram channels, cloud folders and other resources into open
formats (WARC/WACZ, BagIt, JSON). Read `docs/01-concept.md` for the why and
`docs/02-technical-specification.md` for requirements. Decisions are in `docs/adr/`.

## Priorities

CLI and the agent skill come first (ADR-0015): release 0.1 is the `maruvan` CLI and the
skill, 0.2 the MCP server and the Claude Code plugin. From 0.3 on each release has one
subject and finishes it (ADR-0037): 0.3 the interface in the browser (`maruvan serve`), 0.4
viewers and search, 0.5 monitoring, 0.6 new sources, 0.7 the desktop app, 0.8 LLM, 0.9 social
networks and clouds. The release of a requirement is in the tables of the specification: do
not build one of a later release, and do not start GUI work, unless asked.

## Layout

- `packages/maruvan-replay/` — ReplayWeb.page under AGPL-3.0-or-later (ADR-0038): unmodified
  files, `replaywebpage.json` with versions, sources and checksums, no Python code. Never edit
  or import it; `scripts/vendor_replay.py` takes a newer release. The extra `maruvan[view]`
  installs it.
- `schemas/` — package `maruvan-schemas`: JSON Schemas (public contracts).
- `packages/maruvan-core/` — data model, project format, plugin API, describe, `cite.py`
  (citation lines of captures, FR-CLI-10), and `search.py`: the search index (ADR-0030),
  SQLite FTS5 in `<storage>/search/` (in the user cache for a read-only storage), brought up
  to date with the finished captures by every first page of `maruvan search` and the MCP
  tools `search` and `get_entity`, rebuilt in place by `maruvan reindex`. `query.py` has the syntax of
  a query (ADR-0045): `author:`, `site:` and `type:` are words of the column `tags`; `file_types.py`
  says what a file is. Filters and facets read only the numbers of `facts`; the facets are counted by
  `groups`. A change of the tables raises `SCHEMA_VERSION` and goes into
  `scripts/measure_search.py` too. Tests in `tests/test_search_facets.py`. `doctext.py` (ADR-0046)
  reads the text of PDF, DOCX, ODT and text files in a child process with limits (`TextReader`);
  `files` has the documents of the index, `texts` what was read, by SHA-256. `read_documents` adds
  them after the captures, one short transaction for each, with the index closed while it reads. A
  change of what a reader gives raises `READER`. Tests in `tests/test_doctext.py` and
  `tests/test_search_documents.py` use `tests/documents_fixture.py`. `recorded.py` (ADR-0047) is the
  only reader of a content that may be only in a WARC record: an entity `file` with `file: null`, a
  `raw_ref` to the record and the SHA-256 of its body in `content_hash`. `place_of` says where it is,
  `Contents` gives a temporary copy and checks it; `places` of the index has the place in every
  capture. `tests/capture_contract.py` reads every such file of the tests. Tests in
  `tests/test_recorded.py`. `catalog/`: the
  catalog `<storage>/maruvan.db` (ADR-0032), SQLite through SQLAlchemy 2 Core (no ORM,
  portable SQL, ADR-0008), Alembic migrations in `catalog/migrations/versions/` applied on
  open (a new revision also goes into `REVISIONS` of `db.py`; `tests/test_catalog.py`
  compares migrations and `schema.py`); `jobs.py` records every registered run as a job
  (`JobRecorder`: an event sink plus a thread for events, heartbeat and cancel) and holds the
  queue (`enqueue`, `claim`, `hold`, `settle`), `index.py` the projects and captures, rebuilt
  by `maruvan reindex`; `backup.py` (NFR-REL-02) copies it once a day to
  `<storage>/backups/` and restores a damaged one. A catalog error never stops a capture. `maruvan run --queue` queues a
  checked project; `maruvan worker` (`maruvan_cli/worker.py`) runs each queued job as a
  `maruvan run` process with `MARUVAN_JOB_ID` and `MARUVAN_JOB_OWNER`, which records the job
  under the worker's lease (`claimed_by`); tests in `tests/test_queue.py`. A lease also runs out while
  the computer sleeps: `reap` gives a job whose process is still there one lease more, `Beats` says
  when a heartbeat is due by both clocks, and `_take_back` returns a lost job to its run.
  `integrity.py` (FR-STO-16): `check_due` checks captures not checked for 30 days as a job of
  kind `verify` (no project, one at a time); `catalog/checks.py` keeps the last check of a
  capture in `integrity_checks`, which `reindex` leaves alone; `damage_note` is the warning of
  `run`, `jobs` and `worker`. The worker starts `maruvan verify --due` once a day; tests in
  `tests/test_integrity.py`.
  `annotations.py` (FR-STO-15): what `maruvan annotations` takes as a target, and the
  export (schema `annotations`); the rows are in `catalog/annotations.py`, are user data
  the folders do not hold, and survive `reindex` and the deletion of their target. Finished
  and imported packages are read-only (`package.make_read_only`, files only): a test that
  damages one makes the file writable first. Tests in `tests/test_annotations.py`.
  `location.py` (FR-STO-14): which folder is the storage (`--storage`, `MARUVAN_STORAGE`,
  `storage:` of the settings file in `settings.py`, the built-in one) and whether it is
  there; `StorageWatch` is for processes that live long. A missing storage raises
  `StorageUnavailable` (exit 8, not an `Unavailable` resource), and nothing may be created in
  its place: the runner looks at the package folder every `STORAGE_CHECK` seconds. Catalog
  connections are not kept open between transactions, because the system kills a process that
  touches the WAL index of a disk that is gone. `relocate.py` is `maruvan storage move`
  (`maruvan-moving.json` in both folders while it copies). `package.is_companion` knows the
  `._NAME` files of macOS on ExFAT, `delete_tree` deletes such trees. Tests in
  `tests/test_storage_location.py`; `MARUVAN_CONFIG` names a temporary settings file in all
  tests.
  `schedule.py` (ADR-0050, FR-SCH-01…03) is the arithmetic of the section `schedule` (`Every`, `Cron`, `Window`,
  in local time over a change of the clocks) and `set_schedule`, which writes it with the comments kept
  (`project_edit.py`). `scheduler.py` reads the stored `project.yaml` files: `Scheduler.tick` puts what is due into the
  queue as jobs of origin `schedule`, `decide` has the rules (missed runs are one, a busy project skips, a closed
  window waits), and `overview`, `about` and `change_schedule` are for the CLI and the interface. The file says when;
  the table `schedules` (`catalog/schedules.py`, migration 0008) has only how far it got, and `advance` writes that
  and the job in one transaction, so two workers may look at once. `not_before` and `not_after` of a job are its
  window. A pause is `.maruvan-schedule.json` in the project folder; `maruvan import` leaves one in a project of
  somebody else, and `_new_schedule` of the MCP server names a new schedule in its question (`_new_keep` new rules of `keep`). The worker ticks when
  `Scheduler.due` says so, retries scheduled jobs after a failure of the network, and takes only jobs without
  `needs_network` while `connection.online()` is false (FR-NET-08; it asks the system for a route and sends
  nothing). `tick`, `overview` and `about` take the time and the zone, so the tests turn the clock: tests in
  `tests/test_schedule.py`, `tests/test_scheduler.py` (a year of random schedules), `tests/test_schedule_run.py` (AC-26, real
  runs) and `tests/test_ui_schedules.py`.
  `notify.py` (ADR-0051, FR-SCH-04) has the section `notify` of a project: `Rules.of` gives what counts (without
  the section a project with a schedule tells of everything), `judge` says for the counts of a capture whether they
  are told, and reads both versions of the changed objects only for `text` (`text_share` of `versions.py`), for a
  minute at most. `catalog/notifications.py` (migration 0009) has the rows, of kinds `changes`, `failed` and
  `damaged`: `record_changes` writes the first in the transaction of the counts, `settle` the second for jobs of origin
  `schedule` (`tell_ended` of `reap` when the worker is gone; `jobs.told`), `record_check` the third; unread failures
  of a project are one row (`times`). `page_notifications` with `every` is the list of the page Monitoring:
  captures with changes that nobody was told of are in it too. A capture is earlier by `started_at`, then `id`
  (`_made_before`). `Worker.told` has what the runs told. Nothing is sent anywhere, and a project file must never
  name an address or a command for it. Tests in `tests/test_notifications.py` (the rules),
  `tests/test_notifications_run.py` (real runs, the commands, the API) and `tests/test_ui_notifications.py`.
  `keep.py` (ADR-0052, FR-SCH-06) has the section `keep` of a project: `plan_captures` says for every capture why it
  stays (a rule, `only_copies`, `annotated`, `needed`, `proof`) or that it goes, and `move_out` puts those into the
  trash (`reason` `keep` in `maruvan-trash.json`), never further. The runner does it after the comparison
  (`_Job.thin_out`), and a failure there only warns; `maruvan captures prune` does it at once. The rules count all
  captures and once more only the complete ones; a damaged capture stops everything (`blocked`). `History.last_copies`
  and `History.proofs` read `objects.whole` and `objects.proved`. Strategies ask only once about what is gone, so in
  a project with `keep` the runner writes a line `gone` with `capture` and `since` into each new capture for all that
  is known to be gone (`Previous.gone`, `_with_gone`), and `_judge_lost` takes such a line as confirmed: without it
  the object would come back when the capture that found it leaves. `Storage.lock(moving=True)` marks a short lock:
  others wait for it (`MOVE_WAIT`) instead of a conflict. Tests in `tests/test_keep.py` (the rules, random projects
  against whole ones, real runs, the commands, the API) and `tests/test_ui_keep.py`.
  `sharing.py` (ADR-0053, FR-STO-07): a file that an earlier capture of the project has too is made a clone of
  that one, or a hard link, or stays a copy; there is no folder `blobs/`. `SharedFiles` finds it by SHA-256 in
  the manifests, the newest capture first, and compares both files before `share`. A clone is made as soon as
  a strategy says `package.register(…, sha256=)`, a hard link only when the package is being closed, because
  what is written into it is written into the other capture too. `choose_policy` of `payload.py` (strategies)
  leaves such a file out of WARC with `payload_policy: auto`. The import and `relocate.py` share too. A failure
  never stops a capture. `MARUVAN_SHARE_FILES` is `auto`, `clone`, `link` or `off`. Tests in
  `tests/test_shared_files.py` (AC-28) ask the disk where a file lies (`place`).
  `templates.py` (ADR-0054, FR-PRJ-11): a template is a project file with `kind: template` and without `id`, `name`
  and `target`; built-in ones in `project_templates/` (their texts are in the three catalogs too), those of the user in
  `templates/` beside the settings file. `fill` puts the sections of one into a draft as texts, with their comments:
  options of the user win, `only_options` is for the form of the interface, which shows them all. `_check` validates a
  template as a project that has its sections. `upgrade.py` (FR-PRJ-13) is `maruvan project upgrade`: so far only the line
  `maruvan:` changes, a real migration goes into `upgraded`; a stored file changes under the lock, and `_still_in_sync`
  keeps the user's own file from a conflict. `create_project` of the MCP server pauses the schedule of what an agent
  stores (`_held` of `mcp/server.py`, `paused_by` gives `agent`) until the user says yes to the question that names it;
  `_runs` are the sections that count. Tests in `tests/test_templates.py` (AC-29) and `tests/test_ui_templates.py`.
  `project_edit.py` (ADR-0055, FR-PRJ-03) is the only writer into a project file that somebody wrote: `rewrite`
  compares the text with what is wanted and changes only the lines that differ (`_Edit`, over the nodes of ruamel),
  reads the result again, and falls back to the library (`_written_anew`), whose result is checked too.
  `change_stored` of `transfer.py` changes a stored file: `expected` is the SHA-256 that the edit was made from
  (`FileChanged`), and `id`, `name` and `collection` never change there. `Storage.register(source=)` leaves the
  stored copy alone when it is what runs, so that the user's own file does not undo an edit (FR-PRJ-15). Tests in
  `tests/test_project_edit.py` (random files and edits), `tests/test_project_settings.py` (AC-29, the API) and
  `tests/test_ui_settings.py`.
  `history.py` (ADR-0049): what is new, changed, gone, returned and missing in every capture of a
  project, in `<storage>/history/<project_id>.sqlite` (in the user cache for a read-only storage),
  found by comparing the captures; a package has only observations. `open_history` brings it up to
  date: a capture after the last one is added, any other change builds it again. `revision_of` says
  what a version is, `_find_lost` what is gone, `_judge_lost` holds a mass disappearance back until
  the next capture. A change of a rule or a table raises its `SCHEMA_VERSION`. `checked.py` has the
  observations beside the entities: the lines of `RunOutput.checked` (`checked.jsonl.gz`) and the
  areas of `coverage.checked`. `storage.*` and `cloud.*` report them (`listed.py` of the strategies):
  a line for everything that a list named and that has no entity, and the listed area without the
  branches whose list is not known to be whole; an answer that may not be a whole list goes into
  `except`. `wiki.*` report them too (`_checked` of `wiki/base.py`): `list_pages` and `list_files` of an
  engine return whether the list is known to be whole (`Listing.doubt` for an answer that is not), else
  the area is a `part`, which proves nothing; `chosen` says what the project chose (`only`), and the
  history keeps that for every object (`objects.chosen`, `_holds`). XWiki never proves the end of its
  list (`PageList` of `wiki/xwiki_list.py` reads on after empty windows, `tests/test_xwiki_list.py`), so
  `ask_about_known` asks about every known page that is not in it (`wiki/xwiki_absent.py`): what
  opens is saved, `gone` is a 404 and an empty `/history` while a saved page still has one, 401 says
  nothing. `cms.wordpress.api` claims no area, because WordPress leaves records out of its lists without a
  word: `wordpress/absent.py` asks the site about every record of `ctx.previous` (`previous.py`,
  `History.known`: what the same strategy saw at the same address with no more rights) that the capture
  does not have (`include=`, with a witness in every request), and each answer is a line; `checked` in the
  coverage is `[]` when all have one, else `None`, which the runner leaves out. `telegram.*` do the same
  with the numbers of messages (`telegram/absent.py`, `_absent` of both strategies): a gap proves nothing,
  because the preview shows an album under one number. They ask only within what the run read, not when
  the name was another chat before (`other_chat`, `other_channel`), and give a `part` when not all have an
  answer; `media_line` names every file that is not saved. `web.site.http` claims no area
  either (`site_absent.py`): when the queue is empty, `Crawl._ask_about_known` queues the known addresses
  that no link led to (`via` is `earlier_capture`), under the rules and limits of the project, and what
  opens is saved. `gone` is a 404 or 410 of this run (`_answered_before`: not one of the run before a
  resume or of a continued capture) from a host whose last opened page opens once more (`_settle_known`).
  The tables `known` and `checked` are in the frontier.
  `record_changes` of
  `catalog/index.py` writes the counts into `captures.changes_json`; the runner calls it after the
  job is finished, the commands that move captures once for each project (`_compare` of the CLI). Tests in `tests/test_history.py` (the rules, with
  `tests/history_fixture.py`), `tests/test_history_run.py` and `tests/test_listed_folders.py` (the
  five folder strategies, with one tree on every test server of `tests/folders_fixture.py`), and
  `tests/test_listed_wikis.py`, `tests/test_listed_wiki_engines.py` and
  `tests/test_listed_xwiki.py` (the wikis, with `tests/wikis_fixture.py`), and `tests/test_listed_wordpress.py` (with `tests/blog_fixture.py`), and
  `tests/test_listed_telegram.py` (both strategies, with `tests/chats_fixture.py`), and
  `tests/test_listed_websites.py` (with `tests/pages_fixture.py`).
  `chain.py` (FR-VER-02, FR-VER-08): an incremental capture and those it stands on. `base_of` finds the chain
  that a run may go on from, or why it has to be full; `whole_entities` reads a capture together with its
  chain (`HELD` marks an entity that another capture has), and everything that shows a capture whole uses it;
  `dependents_of` is what `captures delete` asks. A line `same` names the capture with the content, and the
  history takes that one (`_take_same`); a holder that is not here is `away`, never `gone`. The runner sets
  `ctx.previous.chain` for a strategy with the capability `incremental` and no option of that name
  (`saves_changes_only`); a resumed capture keeps its mode. The five folder strategies compare the *mark* of a
  file (`listed_mark` and `saved_mark` of their `entities.py`) through `unchanged.py`; no mark, no line. The
  catalog has the mode in `captures.mode` (migration 0007). `web.site.http` has no list to compare: `Crawl._ask`
  names the version of the earlier capture in its request (`site_unchanged.py`: `EarlierSite.find` looks it up in
  the indexes of the chain, `restore` gives the content behind a 304 or `None`, and then the page is asked for
  whole), and the answer is an `Unchanged`, whose `came` is what the site sent. It becomes a revisit record, a
  line of the index with `earlier`, and for a page or a document a line `same`. `webchain.py` has the format of
  `earlier` and `WholeIndex`, the index of a chain for a player: `VirtualWacz` and `write_wacz` use it. wabac.js
  takes the parts of a page at the time of its record, so an address has one version there: what repeats an
  original that changed gets a record of its own (`write_repeats`), and what is missing is left out. `wiki.*` ask
  every page for what tells its version (`find_unchanged`, `unchanged` of `WikiCapture`) and compare the page as it
  would be with the entity of the earlier capture (`is_same_page` of `wiki/unchanged.py`), before the old versions
  are asked for; a page that changed is saved with all its history. `page_options` of an engine are the options that
  change what is saved of a page. A new file of a page that did not change has as `parent_id` the id that the page
  would have in this capture (`page_capture` in its row): `_find_named` of `chain.py` and
  `_name_unchanged` of `history.py` find the page, and in the same way what `attachments`, `author`, `thread_id`
  and `reply_to_id` name. `cms.wordpress.api` reads all lists in every capture (wparc is not changed) and leaves
  out what `EarlierRecords` of `wordpress/unchanged.py` knows: `mark_of` compares the whole entity, but of a
  medium only what tells its file, because plugins change the records of all files. `NotedRecords` does the same
  for the normalizer from the lines `same`; `author` in a line is the author of a held medium who is called
  otherwise now. Tests in
  `tests/test_incremental.py` (AC-25: a chain against full captures of the same random history),
  `tests/test_incremental_websites.py` (the same for a site, with what a player finds, and a real browser),
  `tests/test_incremental_wikis.py` (the same for eight wikis of `tests/wikis_fixture.py`),
  `tests/test_incremental_wordpress.py` (the same for a blog of `tests/blog_fixture.py`), all
  with `tests/chain_fixture.py`, and `tests/test_ui_incremental.py`.
  `compare.py` is `maruvan captures diff` (FR-DIFF-01…03, AC-27), for the interface too: which objects
  differ says `History.between` (the states at two captures, never the entities of two packages;
  `_difference` has the rules), their versions are read from the packages. The `revision` of an event has the
  attachments in it, `edited` says that it is another version. `textdiff.py` finds the words that differ, with a
  limit of work. Tests in `tests/test_compare.py` (random histories against the source),
  `tests/test_compare_sources.py` (real runs) and `tests/test_textdiff.py`. `timeline.py` (FR-VER-06) is
  `maruvan captures state` and `maruvan captures history`: a project at the time of a capture, which knows
  only what the captures up to it said, and the events of one object (`tests/test_timeline.py`). Both and
  `compare.py` read the versions that the history names through `versions.py`.
  `languages.py` (ADR-0048): the five languages of the interface and that of a locale. A text of the
  core or a strategy is written in en and ru where it is used; hy, fr and de are in
  `locales/<language>.json` by the English text, a text with a value as a template. A changed or new
  text goes into all three catalogs (`tests/test_languages.py`); `describe` stays in en and ru.
- `packages/maruvan-strategies/` — built-in strategies, registered via the `maruvan.strategies`
  entry point group: `file.http`, `web.site.http`, `web.site.browser`, `web.page.browser`, wiki strategies
  `wiki.*` on the shared framework in `wiki/` (ADR-0019), `storage.ftp` in `ftp/` (anonymous
  FTP on `ftplib`; tests use `tests/ftp_server.py`), `storage.s3.public` in `s3/` (public
  bucket listing without a signature; tests use `tests/s3_server.py`),
  `cloud.nextcloud.public` in `nextcloud/` (public shares over WebDAV; tests use
  `tests/nextcloud_server.py`),
  `cloud.yandex_disk.public` in `yandex_disk/` (public API listing in WARC, files by
  ydiskarc through the tool adapter, checked against API MD5/SHA-256; tests use the fake
  API and fake ydiskarc of `tests/yandex_disk_server.py`),
  `cloud.gdrive.public` in `gdrive/` (web endpoints of Google without a key, or Drive API v3
  with an `api_key:NAME` credential; tests use `tests/gdrive_server.py`),
  `import.google.takeout` in `takeout/` (reads `target.path`, project format 1.1, ADR-0020;
  tests build exports in `tests/takeout_fixture.py`),
  `import.mail` in `mail/` (mbox, EML, EMLX, Maildir, PST through `readpst` found on
  `PATH`; entities are a generator over the SQLite state; tests use
  `tests/mail_fixture.py` and a fake readpst; readpst runs through the tool adapter),
  `telegram.channel.preview` in `telegram/` (HTML of t.me/s/ through the small DOM of
  `htmltree.py`, no parser dependency; tests use the fake preview of
  `tests/telegram_fixture.py`), `telegram.channel.mtproto` in `telegram/` (user account,
  ADR-0003: the port `TelegramClientPort` in `client.py`, the only Telethon import in
  `telethon_client.py`, optional `telegram` extra; login `maruvan auth login telegram` with
  prompts in the user's terminal, sessions `telegram:NAME`; tests use the fake client of
  `tests/telegram_fake.py`, never Telegram),
  `cms.wordpress.api` in `wordpress/` (wparc through the tool adapter: `ping`, `dump` into
  `data/raw/wparc/`, `getfiles` in `.tmp/wparc-files/` with a filtered, path-safe media
  list; flags of wparc 1.0.9 only for that version; `find_endless` stops wparc before 1.0.10
  on a route that ignores `page`; `RouteLog.cut_short` finds a route that wparc left at an empty page
  before its last one, reason `route_cut_short`; a login goes as a netrc file via
  `NETRC`, never in arguments; entities with sanitized `content_html` from `content.py`;
  tests use the fake wparc and local site of `tests/wordpress_fixture.py`). Browser strategies need
  the optional `browser` extra (Playwright); `browser.py` launches an installed Chrome or Edge
  and never downloads a browser by itself.
- `packages/maruvan-cli/` — package `maruvan`, the CLI (Typer). Thin layer over the core.
  Human output goes to stderr through `console.py` (events, progress line, logging);
  results go to stdout. `choice.py` is the strategy choice card of `project new` in a
  terminal (FR-CLI-12); without a TTY or with `--json` nothing asks. Emit `log` events
  (`info` milestones, `debug` details) from the core and strategies instead of printing. `mcp/` is the MCP server `maruvan mcp`
  (ADR-0028) on the official `mcp` SDK, optional extra `maruvan[mcp]`: `server.py` has the
  tools (names of FR-AGT-21/22, documents of the CLI `--json`), without
  `from __future__ import annotations` because the run confirmation is an
  `Annotated[..., Resolve(closure)]`; `jobs.py` runs captures as
  `python -m maruvan_cli run --json --progress json` processes and cancels them with
  SIGTERM; `http.py` is the local Streamable HTTP transport (`--transport http`): loopback
  only, a random token per run in a 0600 file, Host, Origin and token checked by its own
  ASGI layer, `--print-headers` for a headers helper. A run needs a dry run `plan_id` of
  the unchanged file and the user's yes through elicitation. The captures are jobs of
  origin `mcp` in the catalog: `run_project` queues one through
  `RunRequest(queue_for=holder)`, the server claims it by id under the limit shared with
  `maruvan worker`, and `job_status`/`list_jobs` read the catalog; over HTTP they live
  until the server stops. Tests (`tests/test_mcp_server.py`, `tests/test_mcp_jobs.py`) use
  the SDK client in process, in both protocol eras, real capture processes against
  `tests/http_server.py`, and a real `maruvan mcp --transport http` process on a free port.
  `serve/` is the server of the interface, `maruvan serve` (ADR-0039), on the standard
  library server of `maruvan_core.viewer`, without a new dependency: `Interface` in
  `__init__.py` puts it together and runs the `Worker` of `maruvan worker` in a thread;
  `server.py` checks `Host`, `Origin` and the token (`Authorization` only, never a cookie; the
  browser gets a one-time code); `ROUTES` in `routes.py` is the only list of paths, and the
  OpenAPI document is made from it; `api.py` knows nothing of HTTP and calls the functions of
  the commands; `events.py` finds changes in the catalog, so captures of other processes are
  seen too (`project_states`: a project that any process wrote, such as after captures went to the trash); `views.py` gives every open capture an origin of its own. The pages are
  built from `ui/` into `serve/ui/`, which is committed. A limit that stopped a job is raised by
  `POST /jobs/{id}/resume` with `limit` (`raise_limit` of `limits.py`); the language and the
  theme are in the settings file (`settings.py`), because the port, and with it the origin of
  the pages, is new in every run. `opened.py` keeps the captures that a viewer has open (`Opened`,
  the last four) and has `FilesServer`, which gives their files on an origin of its own, the only
  one that the CSP of the pages names. `feeds.py` (ADR-0041) opens a channel as a feed. The feed
  is `maruvan_core/feed.py`, a temporary SQLite file made from the entities (albums, comments,
  days, search through the index of `search.py`); `richtext.py` makes blocks and runs of
  `content_html`, so the pages never get HTML of a source. Tests in `tests/test_feed.py` and
  `tests/test_serve_feed.py` use `tests/channel_fixture.py`. `trees.py` (ADR-0042) does the same
  for captures of only files and folders: `maruvan_core/files.py` is the tree, `document.py` makes
  nodes of Markdown and HTML, and both viewers share `maruvan_core/opened.py` (the temporary
  SQLite file; the dates and addresses that a page may get). The documents of a site are in folders
  that `folders_of` makes of their addresses; no entity knows them. The viewer of the browser shows a
  PDF. Tests in `tests/test_files.py` and `tests/test_serve_files.py` use
  `tests/folder_fixture.py`. `blogs.py` (ADR-0043) opens a site from its CMS: `maruvan_core/posts.py`
  has the posts, and the pages, the terms and the comments as trees that `_walk` puts in order;
  `page_key` finds the post that a link names. Its media library is `trees.py`. Tests in
  `tests/test_posts.py` and `tests/test_serve_posts.py` use `tests/site_fixture.py`. `packages.py`
  (ADR-0044) shows what every capture has on the disk: `maruvan_core/package_files.py` is the tree of
  `files.py` over the files of the package, where the id of a file is its path, and has the events
  of the job log; `records.py` has the records of a WARC file in a temporary SQLite file and reads
  a content from its place. Tests in `tests/test_package_files.py` and `tests/test_serve_package.py`
  use `tests/package_fixture.py`. `searches.py` (ADR-0045) is the search over the whole storage: a thread
  brings the index up to date after every capture (`Hub.on_change`), so a request never waits for it;
  `views.py` opens a capture at an entity (`item`) in the viewer that shows its kind (`SHOWN`). Tests
  in `tests/test_serve_search.py` and `tests/test_ui_search.py` use `tests/library_fixture.py`.
  `differences.py` gives the document of `compare.py` to the tab "Changes" (`Changes.tsx`), without paths and
  with the beginning of a long text; `capture.compared` tells the pages that a run counted the changes of
  its capture. Tests in `tests/test_serve_diff.py` and `tests/test_ui_diff.py` (AC-27). `histories.py`
  (FR-VIEW-24, FR-VER-06) is `timeline.py` for the viewers: every item of a viewer has `objects` (`kind` and
  `native_id`, the same in every capture; `object_of` of `opened.py`), the pages ask for their marks in one
  batch (`versions.tsx`), which reads only the history, and for a history when it is opened; `Gone.tsx` lists
  what was gone by a capture, the viewers themselves show only what the capture has. FR-VIEW-13: `Views.open`
  finds the `item` of another capture through `entity_twin` of `search.py`, and `page` opens a site at an
  address, which `shell.js` tells the interface (`postMessage`); a saved page can forge it, so it is only
  looked up. Tests in `tests/test_serve_versions.py` and `tests/test_ui_versions.py`. `logfile.py` (NFR-MAINT-07) is its log, JSON Lines with rotation in
  the log folder of the user (`MARUVAN_LOG_DIR` in tests): never log a request, addresses of saved
  pages have a secret. Tests in `tests/test_serve.py` talk to it over HTTP.
- `ui/` — the pages of `maruvan serve` (ADR-0040): React and TypeScript, Vite, Biome, npm packages
  only from `package-lock.json` (`npm ci --ignore-scripts`, Node.js 24+). Six screens in
  `src/screens/` (`Monitoring.tsx` has the schedules, with `src/components/schedule.tsx`, and the notifications, with
  `src/components/notices.tsx`; `Project.tsx` has the rules of `keep` in `src/components/keep.tsx` and the tab `Settings.tsx`, whose form keeps only
  the edits of the user, `src/change.ts`, and sends a merge patch), and the viewers `Feed.tsx` (a channel), `Files.tsx` (folders and files, and the
  media library of a site), `Posts.tsx` (a site from its CMS) and `Package.tsx` (the job log and the
  WARC records, inside `Files.tsx` over the package: the tab "Capture files") on the long list of
  `src/components/stream.tsx` with the fields of `src/components/filter.tsx` (tests in
  `tests/test_ui_feed.py`, `tests/test_ui_files.py`, `tests/test_ui_posts.py` and
  `tests/test_ui_package.py`); `Search.tsx` is the search, `src/components/quick.tsx` the quick command
  `Ctrl/Cmd+K`; every text is in
  `src/locales/`, one file for each of the five languages (raw text in JSX is a lint error), Armenian
  numbers and dates in `src/armenian.ts`, because Chrome has none; `src/api/schema.ts` is
  generated by `scripts/gen_api_types.py`. After a change run `npm run build` and commit
  `serve/ui/`: `tests/test_ui.py` compares the digest of the sources, the types and the
  languages. `tests/test_ui_browser.py` goes the way of the user in a real browser (AC-23) and
  runs axe-core. A new npm package needs a license of the allow-list
  (`scripts/check_licenses.py` reads `serve/ui/licenses.txt`) and the user's yes.
- `integrations/agent/` — `skill/` is the `maruvan` agent skill (Agent Skills format, English;
  `SKILL.md`, `references/` per resource class, `examples/`), `evals/evals.yaml` the AC-18 test
  requests (kept outside `skill/`). The skill reads strategies and options from `describe`,
  never lists them. `tests/test_agent_skill.py` fails when a command, flag, option, strategy
  id or example project in the skill drifts from the CLI, or when `metadata.version` differs
  from `maruvan_core.__version__`: update the skill together with the CLI. `plugin/` is the
  Claude Code plugin (ADR-0029): `.claude-plugin/plugin.json` (version = the shared
  version), `.mcp.json` (`maruvan mcp --require-elicitation`), the commands
  `skills/archive/`, `skills/archive-status/` and `skills/archive-search/` (MCP tools only,
  `mcp__plugin_maruvan_maruvan__*`), and
  `skills/maruvan/`, a copy of `skill/` made by `scripts/sync_plugin_skill.py` (edit the
  original, then run the script; `tests/test_claude_plugin.py` checks the copy). The
  marketplace is `.claude-plugin/marketplace.json` at the repository root.
- `tests/` — pytest; fixtures in `tests/fixtures/`.
- `scripts/` — maintenance scripts: the generator of the strategy reference,
  `sync_plugin_skill.py` (the skill copy of the plugin), `build_skill_archive.py` (the ZIP
  of the skill for Claude.ai and the Claude API, ADR-0031; `description` there is
  `metadata.short-description`, up to 200 characters; tests in
  `tests/test_skill_archive.py`), `measure_crawl_memory.py` (the memory of `web.site.http` with
  a million URLs, NFR-PERF-06, run before a release), `measure_search.py` (the search in millions of
  documents, NFR-PERF-08, the same), `run_tests.py` (the tests in parts, see Rules; its lock files and
  the times of the files are in `maruvan-tests` of the user cache; tests in
  `tests/test_run_tests.py`) and `check_licenses.py`, which checks the licenses of the runtime dependencies against the
  ADR-0001 allow-list and writes `packages/maruvan-cli/THIRD_PARTY_LICENSES` (`--write`).
- `docs/` — documentation home `docs/README.md`. User and developer docs in English:
  `getting-started/`, `guides/`, `concepts/`, `reference/` (`strategies.md` is generated by
  `scripts/gen_strategy_reference.py`), `development/`, `roadmap.md`. `ru/` is their
  Russian translation at the same paths (`ru/reference/strategies.md` is generated too);
  change a page and its translation together. Design docs in Russian: concept, spec,
  strategy catalog, ADRs, specs of Ruarxive tools, research.

Planned, not created yet: `desktop/`; `packages/maruvan-server` waits for 1.0. The MCP server lives in `packages/maruvan-cli/src/maruvan_cli/mcp/`.

Core flow of `maruvan run` (direct mode): `runner.py` validates the project, registers it in
`storage.py`, opens a `PackageWriter` (BagIt, `.partial` then atomic rename), gives the strategy
a `JobContext` (HTTP session with WARC recording, events), writes entities and `maruvan.json`.
The job log (`joblog.py`, FR-JOB-10) taps the events of the run into
`data/logs/maruvan.jsonl` and is closed before the package is sealed.
Per-host rate (`pacing.py`, FR-NET-15): strategies wait with `ctx.pace(url, interval)` (or
`HostLimiter`, which uses `ctx.pacer`); the turns are shared by all processes through
`pacing.sqlite` in the user cache (`MARUVAN_PACING_FILE`, a temporary file in tests).
Free disk space (`diskspace.py`, FR-JOB-09): `DiskGuard` pauses a capture below a reserve of
max(5 GB, 5%) (`MARUVAN_MIN_FREE_SPACE`, `0` in tests); `HttpSession`, tools and
`ctx.disk_guard` wait on it, and the dry run warns when the estimate does not fit.
A file that cannot be written (`writing.py`, NFR-REL-01): `Writes` of the recorder and of `HttpSession`
turns the first `OSError` into a `WriteFailed`, which is neither a `MaruvanError` nor an `OSError`, and
refuses every write after it. `start_warc` tries the file out before the first request, because
only the system knows how long a path may be. `_while_there` of the runner looks at `ctx.write_failure`
while a strategy runs and when it ends, so none can hide it; one with an `except Exception` lets it
pass (`Crawl.fatal`), or a resumed capture misses the page. Tests in `tests/test_write_failure.py`.
Downloaded files have the `Writes` of `PackageWriter`: `save_file` and `move_file` put one under `data/`
and leave none that was cut, `writes.opened` is for a part that a strategy writes itself (`storage.ftp`,
whose `NETWORK_ERRORS` have every `OSError`). Never write a download with `Path.open` or `os.replace`.
An error of the source of the data is not one of the disk (`gzip.BadGzipFile` is an `OSError` too). Such a failure
keeps the partial capture, except when not even the first WARC file could be made. Tests in
`tests/test_write_failure_files.py`.
Progress (`events.ProgressKeeper`, FR-STR-17): the runner repeats the last progress of a
strategy every 2 s while it is quiet (`data.repeat`), not during a `wait` or `waiting`.
Limits (`limits.py`, FR-JOB-16): the runner maps `limits` onto the strategy's own options
(`max_items` to `max_pages`/`max_files`/`max_messages`, the stricter of an explicit option
wins); a capture whose `coverage.stopped_by` is a stop limit makes its job `awaiting_input`.
Pause (FR-JOB-14): `jobs pause` and `jobs cancel --discard` set `cancel_requested_at` and
`stop_mode` (`pause`, `discard`) in the catalog; the run stops at its heartbeat, the job ends
`paused`, or the runner moves the partial capture to the trash; `jobs resume` queues it.
Renaming (`rename.py`, FR-PRJ-12): `project rename` moves the folder, writes `name:` into
the stored copy (and `--file`), records the old name in `<collection>/renamed.json`, which
`Storage.register` checks (exit 6 unless `--force`), and moves trash records along.
Trash (`trash.py`, FR-STO-09): `captures delete` and `project delete` move folders under
the project lock to `<storage>/trash/<deleted>-<id>/` with `maruvan-trash.json`;
`trash restore` moves them back, `trash empty` deletes after a confirmation (`--yes`
without a terminal); the catalog follows through `sync_project` and `forget_project`.
Plugins (`registry.py`, FR-PLG-02..04): each declares `plugin_api` (0.1 when missing),
checked against `PLUGIN_API_VERSION` and `OLDEST_PLUGIN_API`; an incompatible one is
disabled with the reason (`maruvan plugins list`, `describe`). Strategies declare
`permissions`; the runner refuses credentials of kinds a strategy does not declare, and
`Credentials.allowed` refuses them too. A built-in strategy declares both.
Web captures go to `data/web/` in WACZ layout (`web.py`: SURT, CDXJ, pages, datapackage).
Resume: a capture starts as `<dir>.partial` with `maruvan-resume.json`; a strategy with the
`resumable` capability keeps its state under `.tmp/` and continues when `ctx.resume` is true.
WARC files are never appended to after a restart; `repair_warc` cuts a broken tail.
A kill may come between any two steps (AC-04): `web.site.http` writes what belongs to one
response in one transaction (`Frontier.batch`). When the strategy is done and the entities are
written, the runner keeps its `RunOutput` in `maruvan-resume.json` (`_save_output`), and a run
that finds it only finalizes, also for a strategy that cannot resume. `finalize` removes the
state after the rename (`clear_state`, `clear_leftovers`), so a folder is finished by its name
(`package.UNFINISHED`), not by its manifest. `tests/test_crawl_kill.py` kills real runs and
compares them with the site of `tests/crawl_site.py`.
A finished capture is never reopened: `continue_partial` of `web.site.http` (FR-JOB-08) makes
a new capture that copies the WARC files of the latest `partial` one and reads them back
through the crawl (`warcread.py`, `Crawl._replay`) instead of downloading, then crawls the rest.
The rules that find links have a version (`LINK_RULES` of `web_site_http.py`, kept in the
frontier): a resumed crawl that other rules started reads its saved pages again for links
only (`Crawl._reread`, FR-CRW-14), and takes back what they left out of the scope
(`Frontier.take_offsite`). Raise `LINK_RULES` when the rules find more links. `Crawl.home`
(FR-CRW-20) gives a page link or a sitemap at the host with `www.` or without it the host of the project, before
every rule of the queue; targets of redirects, files of pages and the addresses of earlier
captures (`site_absent.py`) stay as they are. Tests in
`tests/test_www_host.py`. The redirects of the first start URL are followed before the sitemaps are read
(`_begin`), because the scope grows with them; the page where they end waits for them (`_open_start`), so its links
come after the pages of the sitemaps, and is recorded with the date of its answer (`Captured.date`). `add_seed` sets
the mark `STARTED` back when a redirect makes the scope grow later, and `_crawl` reads the sitemaps again. The mark
`GROWN` has the number of the last link in `offsite` that was judged before: when the queue is empty, `_take_back`
judges the links up to it again, once for all redirects, and `_take_saved_back` does it for one link when a continued
capture reads its saved page.
`seeds.target` of the frontier has where a start URL leads, `end_of` the last address; a dry run asks with
`follow_start`.
`Crawl.sitemap_urls` reads up to `MAX_SITEMAPS` sitemaps, each once (FR-CRW-21);
those beyond go into the table `offsite` as `sitemap_limit`, never into a list. Only pages that `scope`,
`include` and `exclude` keep count for `max_pages` (`_kept_pages`, `_judge_listed`); the first `OTHERS_LISTED` others go
into `offsite`, the rest are counted in the mark `OTHERS`, which `Frontier.skipped` adds. `sitemaps_ended` is the
limit that ended the reading, and `_sitemaps_due` says when a resumed capture reads them again. All of these are of one
reading: `sitemap_urls` sets them back, because the scope may grow and the sitemaps are read twice. `parse_sitemap` raises
`ValueError` for what is not a sitemap, and `sitemap_warnings` names those that were not read. Tests in
`tests/test_sitemaps.py`. `robots.py` (FR-NET-06) reads robots.txt by RFC 9309 for `web.site.http`,
`web.site.browser`, `web.page.browser` and `telegram.channel.preview`; never use `urllib.robotparser`, which knows no
wildcards in Python 3.12. The preview asks for it in every run, and a feed that is closed in a resumed run
ends the capture as partial: a `UsageError` there would delete what is saved. Tests in `tests/test_robots.py`. A resume
compares all options, defaults included, so a new option of a strategy makes the interrupted
captures of the version before `.abandoned`. It compares the source too (FR-JOB-06): `target` of
`maruvan-resume.json` has the masked address and the SHA-256 of `_one_spelling` of it, or of the resolved
`target.path` (`_source_of` of `runner.py`), and another one makes the capture `.abandoned`; a state without
`target` is of an earlier version and goes on. `checks_source` of a strategy lets the address change: its `run`
must then compare the source itself, and it runs again even when the capture only was not closed; so far only
`telegram.channel.mtproto` has it (`_same_chat`). Tests in
`tests/test_resume_address.py`. The exception for options is `adjustable_options` of a
strategy (FR-JOB-17, `plugin_api.adjustable_options_of`): options it reads again in every
run and that do not change what is saved; the runner lets them differ, logs the change and
writes the new values into `maruvan-resume.json`. `web.site.http` declares `concurrency`,
`max_bytes`, `max_duration` and `max_query_variants`. Its trap guard counts the queued URLs
of a path that have a query (table `variants` of the frontier, counted again on resume,
`Frontier.count_variants`), and `Crawl._retake` queues the URLs skipped as `trap:query_variants` that the limit has room
for. A URL skipped before it was queued keeps `cls` NULL in the frontier.
`Crawl._enqueue` leaves a URL that the frontier knows alone (`Frontier.knows`) before the costly
checks, unless the project has hooks; `IgnoreRules` tries the patterns that begin with `^` only at the
start of a URL.
Faults of sites (`tests/test_crawl_faults.py`): `join` of `htmlparse.py` and `Crawl.canonical` give
`None` for a link that is not an address, never an exception; a host is compared in punycode, and
`include`, `exclude` and the ignore sets see it in letters too (`readable_url`). `attributes.py` reads the
attributes of a tag for `htmlparse.py` and `htmltree.py`, because `HTMLParser` of Python 3.12 takes
`&section=` for `§ion=`. The fingerprint of `dupes.py` has the links whose numbers differ, without those to
neighbours. What a site names is asked for through `Crawl._ask`: a public site must not lead to an address
of `maruvan_core/addresses.py`, by its number or by the name it connects to.
Memory of a crawl (NFR-PERF-06): what grows with the site is in the frontier and is read row by
row, never collected in a list: `cdx_rows` and `page_rows` go into `WebIndex.write(entries=,
pages=)`, `saved_entities` is the generator of `RunOutput.entities`, start URLs are read again
from the project (`Crawl.start_urls`) and looked up with `Frontier.is_seed`. The mark `STARTED`
says whether all start URLs and sitemaps are queued; when it is false, a resume queues them
again (a frontier of an earlier version has no mark and goes on with its queue).
`tests/test_crawl_memory.py` measures with `tracemalloc`.
Detection (`detect.py`) runs detectors from the `maruvan.detectors` entry points with a request
budget, at the per-host rate and through the `network` settings of a capture (`netconfig.py`,
FR-DET-17), then assesses installed strategies; `drafts.py` chooses a strategy (ambiguity without
`--policy` is exit code 2) and drafts `project.yaml`. The scope `page` is what the address
itself shows (`_at_address`, FR-AGT-09): a home page or a post without a strategy of its own
becomes a `web.page`, a channel or folder is refused; `cite --collection` cites the result.
Tests in `tests/test_save_sources.py`. The scope `section` (`_section_at`, FR-CRW-22) is that page and
the pages under it: `section_options` gives `scope: prefix` and, for an address without a slash at the
end, an exact `include`; the target stays `site` in the file. Tests in `tests/test_section_scope.py`.
Recommendation (FR-STR-04, FR-STR-15, FR-STR-16): `assess` returns a `Rating` (completeness,
speed, access, reliability; `RATING_WEIGHTS` make the score), warnings as `{"ru", "en"}` texts
and `estimate.requests` counted from the numbers of the candidate, never by new requests; the
core adds `duration_s`. `pros` and `cons` are class attributes in ru and en, what depends on
the candidate comes from `assess`; `detect(language=…)` picks the language, the CLI and MCP
pass `locale_language()`. `tests/test_strategy_ranking.py` checks both languages of every
built-in strategy and who is recommended: add a new strategy to its `CANDIDATES`.
Browser recording (`web_page_browser.py`, ADR-0017): Playwright `response` events are written
to WARC as they arrive; bodies come decoded, so `Content-Encoding` is dropped; ranges and large
bodies are fetched again over HTTP. Browser tests skip themselves when no browser is available.
Browser crawl (`web_site_browser.py`, `web.site.browser`, ADR-0056): `BrowserCrawl` is `Crawl` of
`web_site_http.py` with another way to get a page, so a rule of the crawl is changed there, once for both.
`browser_page.py` has what it shares with `web.page.browser` (`Session` starts the browser, `Traffic` collects
the answers of a tab, `behave` scrolls). A `Visit` is one tab for one address: its answers wait in
temporary files and go into WARC, index and frontier in one transaction, with the date they came (`date` of
`warc.py`); the table `loaded` of the frontier has what is stored already. Its redirects are judged by the
rules of the project, one document after the other. What is not HTML, large files and what a page names
without loading it come over HTTP, with the cookies of the browser (`HttpSession.follow_browser`). An address
after the `#` (`parse_html(routes=True)`) is a page. `route_of` of `maruvan_core/routes.py` is the only rule for
that: `normalize_url` keeps a route, detectors get the link without it (`ProbeContext.route`), `web.page.browser`
opens it, `_check_route` of `project.py` warns when a strategy without a browser should, and no request, record or
index has it. Tests in `tests/test_routes.py`. Requests are intercepted (`context.route`) only
for `robots_policy: all`, because that turns the cache of the browser off. `_open` waits for the page and for
its crash at once. The normalizer (`WebSiteBrowserNormalizer`) takes the texts from
`raw/browser/pages.jsonl`. Tests in `tests/test_web_site_browser.py` use `tests/app_site.py`.
FR-DET-13: `PageInfo.javascript` of `detectors.py` says why a page looks empty without scripts, the candidate
gets `attributes.rendering`, and `needs_browser` of `web_site_http.py` reads it in `assess`. Every website has two
strategies, so a choice is needed; `_kept_strategy` of the runner lets a project file without `strategy.id` go
on with the strategy of its stored copy.
Credentials (`credentials.py`, ADR-0018): projects list references `kind:name` in `credentials`;
`ctx.credentials` resolves only listed ones, and a listed one makes the capture mask cookies
(ADR-0016). Browser profiles (`browser_profile:NAME`) are 0700 folders under the user data dir
(`MARUVAN_CREDENTIALS_DIR` in tests), created by `maruvan auth login browser`; session cookies
are kept in the profile between browser runs. Tests never use the real credentials folder.
Client certificates (`client_cert:NAME`, ADR-0021) are PEM files in the same kind of folder,
mounted by `HttpSession` only for the hosts they are bound to; tests make them with `trustme`.
Application passwords (`app_password:NAME`, `LOGIN:PASSWORD`) and API keys (`api_key:NAME`) come
from `MARUVAN_CRED_<NAME>`, the file named by `MARUVAN_CRED_<NAME>_FILE` or the OS keyring, in
this order, given by the user, never by an agent or a project; `key=` is masked in WARC
(FR-REC-02). `secretstore.py` (FR-AUTH-02, ADR-0034) is the only user of the `keyring` library:
`maruvan auth add` saves the secret there (the passphrase of a certificate key too), the
credential folder keeps a reference in `secret`; a backend below priority 1 counts as none, and
a saved secret does not follow to a new site without a person at the terminal. Tests have no
keyring; the fixture `os_keyring` (`tests/keyring_fixture.py`) gives one made of a file.
Both go only to the hosts the user bound them to with `maruvan auth add KIND --host`
(`CredentialStore.bind_secret`, FR-AUTH-11, ADR-0033): `Credentials.app_password(ref, host)` and
`api_key(ref, host)` refuse any other host (exit 4) and an unverified TLS; `strategies` in the
metadata keeps a credential of any kind to some strategies. A project file cannot read
`${MARUVAN_CRED_…}`. Tests bind a secret first, with `MARUVAN_CREDENTIALS_DIR` set.
Cookies of a login (`cookies:NAME`, FR-AUTH-12, ADR-0035): `maruvan auth add cookies --file
cookies.txt --host HOST` copies those of the named sites into a 0700 folder. `cookies.py` has the
parser and `LoginCookieJar`, the jar of every `HttpSession`: a login has a jar of its own that
only its sites get and fill, never saved with a capture. Requests are built with
`HttpSession._build_request`, never with the httpx client directly. `web.site.http` and `web.site.browser` skip links
that log out (`ends_session`, reason `logout`) when `http.has_login(url)`; a strategy declares
`credentials:cookies` only if all its requests go through `ctx.http`. Host rules are in
`hosts.py`. Tests in `tests/test_cookies_login.py`.
Telegram sessions (`telegram:NAME`, ADR-0003) are 0700 folders with the client session and the
user's API keys, made by `maruvan auth login telegram` (phone, code and 2FA only at its prompts,
never arguments); a lock file lets one job use a session at a time. The runner keeps the
partial capture of a resumable strategy on `Blocked` (exit 7) so the same command continues.
Refusals (FR-JOB-15): raise `ctx.http.refusal(url, status)` for 401, 403, 429 and 451. 403 and
451 are `Blocked` with a proxy hint, 401 and a 403 to a login `AccessDenied`; an API that names
the missing right is `AccessDenied` with its words, a used-up API quota `QuotaExceeded`.
`Blocked.nothing_saved` drops the partial capture when the first request is refused.
`web.site.http` (`Crawl._judge`) asks again for pages that opened before after `BLOCK_SIGNS`
refusals in a row and stops when they are refused too; the queue stays, and a resume asks the
refused URLs again. `error_class` of the exception goes into the result, the `finished` event
and the job. Tests in `tests/test_blocks.py`.
Failures of the network (FR-JOB-07): no `httpx.TransportError` leaves `HttpSession`. `_read`
sends a request again, of any method, when the body of its answer breaks off;
`transport_failure` makes a `ConnectionLost` (exit 1) or, without a connection, an `Unreachable`
(exit 8). The runner keeps the partial capture on both, unless the run was new and got no answer
(`nothing_saved`). A strategy must not take a `ConnectionLost` for a wrong address of an API
(`UsageError`), and one item that never comes whole must not stop every run: `_lose` of
`storage.s3.public` and `cloud.nextcloud.public` leaves it out, and after `MAX_LOST` in a row
puts them back and ends the run. Tests in `tests/test_broken_answers.py` with
`tests/breaking_server.py`, a server in front of any fake one. A body that is not in its
`Content-Encoding` (`httpx.DecodingError`) is a `MaruvanError` at once: the server would send the same
again. What goes into WARC is read with `aiter_raw`, never decoded. `storage.ftp` makes the same two
errors with `connect_failure`, for every connection that fails for good; `fault` of
`tests/ftp_server.py` makes a server mute or hang up at a command. So does `telegram.channel.mtproto`
(`connect_failure` of `telethon_client.py`): `_mapped` keeps what Telegram answers (`TelegramError`,
`MediaUnavailable`) apart from a connection that is gone, and a 5xx is a `ServerFailure`, which leaves out one file or
thread (`_lose`, `put_back`). `_until_lost` ends a request with its connection, because Telethon never answers
one that comes while it connects again. A file reference that expired is a `StaleReference`, which stays inside
`download_media`: it asks for the message again as long as every new one gives a part. `nothing_saved` of a
`MaruvanError` is `True` unless a strategy says that the error came in the middle: this one does for every error
once it is `started`, so a chat that is gone (`ChatNotFound`) does not delete what may be its only copy, and
`_same_chat` refuses to go on with another one that has its name. `_start` writes `cursor` last: a state without
it is not started. Tests in `tests/test_telegram_interrupted.py` break off a run at every request and after every write.
External tools (`tools.py`, FR-STR-11, ADR-0009): a `ToolSpec` from the `maruvan.tools` entry
points (built-in ones in `maruvan_strategies/external_tools.py`); strategies list `tool:NAME`
in `requires` (or `optional_requires`). `find_tool` looks in the managed folder
(`MARUVAN_TOOLS_DIR` in tests), then `PATH`, and checks the version; it never installs a
tool. `Tool.run`/`run_sync` runs it without a shell in `data/raw/<tool>/`, logs to
`data/logs/<tool>.log` with secrets masked, forwards JSON progress, maps exit codes to
`ToolError` classes and SIGTERMs, then kills, on cancel; the runner refuses a strategy whose
required tool is missing (exit 4) and adds used tools to `software` of the manifest. Tests
use the fake tool of `tests/tool_fixture.py`, never real tools. `toolinstall.py`
(FR-TOOL-03): `maruvan tools install|update` puts a tool with `distribution` and `pinned`
into a uv environment `<tools>/<name>/<version>/` with `maruvan-install.json`, only after
the user's yes (`--yes` without a terminal); tests use a fake uv through `MARUVAN_UV`.
Normalizers (`normalize.py`, `rebuilt.py`, FR-ENT-03, FR-ENT-07, ADR-0036): entry points
`maruvan.normalizers`, classes with `id`, `version`, `handles` and `normalize(CaptureReader)`;
`maruvan normalize` builds entities again from the raw layer and keeps those that differ in
`<storage>/normalized/<capture_id>/`, never in the package. Read entities through
`export.iter_entities`, which finds them. Ids come from `capture.ids.of(kind, native_id)`.
`wiki.*` (`wiki/entities.py`), `telegram.*` (`telegram/normalize.py`) and `cms.wordpress.api`
(`wordpress/entities.py`) build the entities of a run with their normalizer too, `web.site.http`
shares `parse_page` and `page_entity` with `web_site_normalize.py`, and the documents of a site
with `site_documents.py` (ADR-0047), which decides only by what the WARC record has: a change there
raises the version of the normalizer. Tests in `tests/test_site_documents.py` use
`tests/papers_site.py`. The file strategies
(`file.http`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public`) share the functions of their `entities.py` with their
`normalize.py`, which reads the WARC records through `WarcIndex` (`warcindex.py`: the last
record of a URL counts, damage is an error) and finds the copy in `files/` with `SavedFiles`
(`saved_files.py`); it looks for answers and never repeats the crawl.
Names in a package (FR-STO-05, FR-STO-12): a path gets `safe_filename` (`file_http.py`), a title
`shown_name`, which is also the rule of the paths up to 0.4, so normalizers look for both (`older` of
`SavedFiles.body`). `PackageWriter` refuses what `fits_manifest` of `package.py` does not take, except in a
partial capture without `names_checked` in its `maruvan-resume.json`, which an earlier version began;
`settle_names` renames what an external tool wrote. Tests in `tests/test_safe_names.py`.
`cloud.gdrive.public` does the same with its `inventory.jsonl` and WARC. `web.page.browser`,
`import.mail` and `import.google.takeout` write what only the capture knows into
`data/raw/browser|mail|takeout/*.jsonl`; for captures of 0.1, without these files, their
normalizers make the same lines from `CaptureReader.package_entities()`. The two imports fill
their SQLite state again and share `iter_entities` of their `storage.py`.
`tests/capture_contract.py` rebuilds every finished capture of the tests (also without the
files of `NEW_FILES`) and wants the same entities. A built-in strategy without a normalizer
fails `tests/test_normalize.py`.
What `PackageWriter.register` says about a file is kept in `.tmp/registered.jsonl` for a
resumed capture.
Import (`package_import.py`, FR-IMP-06): `maruvan import` copies a package (BagIt ZIP or
capture folder) into `<storage>/.import-…`, treats everything in it as untrusted, verifies it
and moves it into the project with the same id, or one made from its `project.yaml`.
Export (`export.py`): WACZ, BagIt ZIP, entities as JSONL and CSV (`CSV_COLUMNS`), and the
static HTML view in `view.py` (FR-EXP-05): pages from the entities through a temporary SQLite
file, media copied under `data/` with package paths, no scripts and a CSP against requests.
`personal_data_warnings` (FR-EXP-08) is shown before every export and in the view.
View (`viewer/`, FR-EXP-11, ADR-0038): `maruvan view` starts two servers of the standard library
on 127.0.0.1 (`server.py`: `Host`, `Origin`, a secret in the path, ranges, one CSP on every
answer). `ReplayServer` is the origin of the saved content: `wacz.py` gives `data/web` as a WACZ
made on the fly (`VirtualWacz`; a large index in blocks and extra pages in a temporary folder),
and `worker.js` loads the unmodified wabac.js and adds the CSP to what it answers, because saved
pages share its origin. What wabac.js does not find, and a page it takes for a query that is not
saved (it takes the query most alike), it asks for at `replay/saved`: `saved_address` of
`wacz.py` looks in the index for the URL, also under the other scheme, with or without `www.`, and
without tracking and session parameters (`sessionids.py`), and says whether the other page is the same one; if not, the
reader gets "Archived Page Not Found". wabac.js reads the addresses of links as UTF-8: the
`TextDecoder` that `worker.js` gives it while it loads keeps the bytes of those in another encoding,
such as windows-1251. Of an index in blocks wabac.js reads the right one at
once only for a page or an `<iframe>`, else seven at a time from the first of the path, so it takes
another query although the right one is saved: `worker.js` gives a `<frame>` out for an `<iframe>`
and asks again for the rest (`askAsPage`). `frames.js` is a part of every saved page
(`injectScripts` of the player): it follows a link that names another frame from inside that
frame, because `sandbox` lets a page change only itself, and so it does with `window.open` of a
script after a click; it shows the place that the address of a page of frames names (`#place`), and
follows the link itself when a script asks the site for that place with a query. Other captures go through `LiveView` of
`view.py`, page by page, in the language of the user (`view_texts.py`) and in local time; an
exported view is English and UTC.
`ShellServer` is the page around it (`shell.js`, `shell.css`, `texts.py` in ru and en) and never
gets saved HTML. `tests/test_view.py` attacks it in a real browser (AC-21), `tests/test_replay.py`
replays a saved site of 500 pages with the site switched off (AC-03).
Tests use a local HTTP server (`tests/http_server.py`) or `httpx.MockTransport`; never hit real
sites in tests.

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
- Dependencies: only licenses from the ADR-0001 allow-list; GPL/AGPL tools only as subprocesses.
  A new or updated runtime dependency means `scripts/check_licenses.py --write`.
- Packaging (`docs/development/releasing.md`): the four packages share one version, kept in
  their `pyproject.toml` files, `maruvan_core.__version__` and the skill's `metadata.version`;
  internal dependencies are pinned with `==` to it. `tests/test_packaging.py` checks this.
