---
paths:
  - "packages/maruvan-cli/src/maruvan_cli/serve/*.py"
  - "packages/maruvan-cli/src/maruvan_cli/logfile.py"
  - "packages/maruvan-core/src/maruvan_core/opened.py"
  - "packages/maruvan-core/src/maruvan_core/feed.py"
  - "packages/maruvan-core/src/maruvan_core/richtext.py"
  - "packages/maruvan-core/src/maruvan_core/files.py"
  - "packages/maruvan-core/src/maruvan_core/document.py"
  - "packages/maruvan-core/src/maruvan_core/commented.py"
  - "packages/maruvan-core/src/maruvan_core/posts.py"
  - "packages/maruvan-core/src/maruvan_core/subtitles.py"
  - "packages/maruvan-core/src/maruvan_core/videos.py"
  - "packages/maruvan-core/src/maruvan_core/package_files.py"
  - "packages/maruvan-core/src/maruvan_core/records.py"
  - "ui/*"
  - "ui/src/**/*"
  - "ui/tests/*"
  - "scripts/gen_api_types.py"
  - "tests/channel_fixture.py"
  - "tests/clips_fixture.py"
  - "tests/folder_fixture.py"
  - "tests/site_fixture.py"
  - "tests/package_fixture.py"
  - "tests/library_fixture.py"
  - "tests/test_serve*.py"
  - "tests/test_ui*.py"
  - "tests/test_logfile.py"
  - "tests/test_feed.py"
  - "tests/test_files.py"
  - "tests/test_posts.py"
  - "tests/test_subtitles.py"
  - "tests/test_videos.py"
  - "tests/test_package_files.py"
---

# The interface in the browser (`maruvan serve`)

## The server

`serve/` is the server of the interface, `maruvan serve` (ADR-0039), on the standard library server
of `maruvan_core.viewer`, without a new dependency: `Interface` in `__init__.py` puts it together
and runs the `Worker` of `maruvan worker` in a thread; `server.py` checks `Host`, `Origin` and the
token (`Authorization` only, never a cookie; the browser gets a one-time code); `ROUTES` in
`routes.py` is the only list of paths, and the OpenAPI document is made from it; `api.py` knows
nothing of HTTP and calls the functions of the commands.

`events.py` finds changes in the catalog, so captures of other processes are seen too
(`project_states`: a project that any process wrote, such as after captures went to the trash);
`views.py` gives every open capture an origin of its own. The pages are built from `ui/` into
`serve/ui/`, which is committed.

A limit that stopped a job is raised by `POST /jobs/{id}/resume` with `limit` (`raise_limit` of
`limits.py`); the language and the theme are in the settings file (`settings.py`), because the port,
and with it the origin of the pages, is new in every run.

Tests in `tests/test_serve.py` talk to it over HTTP.

A list of links (FR-UI-01, ADR-0066) is a `LinkBatch` of `detections.py`: every link is a detection with
an id of its own, so the card of one link and `POST /projects` need nothing of the list; `detect_each` of
the core recognizes them in one thread. `batches.py` makes the document of the table: it runs `choose` of the
commands for each policy among the strategies that work without a login and a missing tool (the same rule as
`obstacle` in `ui/src/links.ts`: change both), and `projects_at` finds projects of the same address, which the catalog
has masked. `detect.batch` comes at most once a second, because the page reads the whole table after it. Tests in
`tests/test_serve_batches.py` and `tests/test_ui_batch.py`.

Dropped files (FR-UI-14, ADR-0073) are `uploads.py`: a page names them, sends each as the body of `PUT /uploads/{id}` (`file=True`
of a `Route`, the only body that is not read before the token is checked) and asks for the import. A list gives its links and is
gone, a web archive moves into `.dropped/` of a new project, whose capture is a usual job, and a package goes through
`import_package`. All copies are in `.upload-…` of the storage until then, and every way out has to delete them: `nothing_left` of
`tests/test_serve_uploads.py` looks. A message must not name the folder of the copy (`_named`). Tests in the same file and in
`tests/test_ui_drop.py`, which drops files as the system does (`Input.dispatchDragEvent`).

## Viewers

`opened.py` keeps the captures that a viewer has open (`Opened`, the last four) and has
`FilesServer`, which gives their files on an origin of its own, the only one that the CSP of the
pages names.

`feeds.py` (ADR-0041) opens a channel as a feed. The feed is `maruvan_core/feed.py`, a temporary
SQLite file made from the entities (albums, comments, days, search through the index of
`search.py`); `richtext.py` makes blocks and runs of `content_html`, so the pages never get HTML of
a source. Tests in `tests/test_feed.py` and `tests/test_serve_feed.py` use
`tests/channel_fixture.py`.

`trees.py` (ADR-0042) does the same for captures of only files and folders: `maruvan_core/files.py`
is the tree, `document.py` makes nodes of Markdown and HTML, and both viewers share
`maruvan_core/opened.py` (the temporary SQLite file; the dates and addresses that a page may get).
The documents of a site are in folders that `folders_of` makes of their addresses; no entity knows
them. The viewer of the browser shows a PDF. Tests in `tests/test_files.py` and
`tests/test_serve_files.py` use `tests/folder_fixture.py`.

`blogs.py` (ADR-0043) opens a site from its CMS: `maruvan_core/posts.py` has the posts, and the
pages, the terms and the comments as trees that `_walk` puts in order; `page_key` finds the post
that a link names. Its media library is `trees.py`. Tests in `tests/test_posts.py` and
`tests/test_serve_posts.py` use `tests/site_fixture.py`. `commented.py` is what it shares with the
videos: trees in one table each, `_walk`, and the comments. `web` of a post (FR-VIEW-42) is an address that
`saved_page` found in the web copy, in the capture that has the post.

`clips.py` (ADR-0072) opens videos: `maruvan_core/videos.py`, with the channels and playlists as a tree that is the
filter `list`. The sort `listed` is the order of the entities, which an incremental capture does not have: `sorts` of
`about` leaves it out. Subtitles are data (`subtitles.py`), because a `<track>` of the server of files would need CORS:
`player.tsx` makes the track of the player and the text below it from the same cues. Tests in `tests/test_subtitles.py`,
`tests/test_videos.py`, `tests/test_serve_videos.py` and `tests/test_ui_videos.py` use `tests/clips_fixture.py`, with
`fixtures/clip.webm`, twelve seconds that every Chromium plays.

`packages.py` (ADR-0044) shows what every capture has on the disk: `maruvan_core/package_files.py`
is the tree of `files.py` over the files of the package, where the id of a file is its path, and has
the events of the job log; `records.py` has the records of a WARC file in a temporary SQLite file
and reads a content from its place. Tests in `tests/test_package_files.py` and
`tests/test_serve_package.py` use `tests/package_fixture.py`.

## Search

`searches.py` (ADR-0045) is the search over the whole storage: a thread brings the index up to date
after every capture (`Hub.on_change`), so a request never waits for it; `views.py` opens a capture
at an entity (`item`) in the viewer that shows its kind (`SHOWN`). Tests in
`tests/test_serve_search.py` and `tests/test_ui_search.py` use `tests/library_fixture.py`.

## What several captures say

`differences.py` gives the document of `compare.py` to the tab "Changes" (`Changes.tsx`), without
paths and with the beginning of a long text; `capture.compared` tells the pages that a run counted
the changes of its capture. Tests in `tests/test_serve_diff.py` and `tests/test_ui_diff.py` (AC-27).
The screenshots in it are files of the two packages, which the server of files gives (`/package/`).

The chart of the same tab (`timeline.tsx`, the axes in `chart.ts`, tests in `ui/tests/chart.test.ts`) is an SVG without a library that
stretches to its width: only lines are in it, and the marks, the labels and the zones for the pointer are HTML at a share of the
width. It is for the eyes and the pointer, so nothing in it takes the focus: what it shows and where it leads has to be in the table
below it too (FR-UI-08).

`histories.py` (FR-VIEW-24, FR-VER-06) is `timeline.py` for the viewers: every item of a viewer has
`objects` (`kind` and `native_id`, the same in every capture; `object_of` of `opened.py`), the pages
ask for their marks in one batch (`versions.tsx`), which reads only the history, and for a history
when it is opened; `Gone.tsx` lists what was gone by a capture, the viewers themselves show only
what the capture has.

FR-VIEW-13: `Views.open` finds the `item` of another capture through `entity_twin` of `search.py`,
and `page` opens a site at an address, which `shell.js` tells the interface (`postMessage`); a saved
page can forge it, so it is only looked up. Tests in `tests/test_serve_versions.py` and
`tests/test_ui_versions.py`.

## The log of the server

`logfile.py` (NFR-MAINT-07) is its log, JSON Lines with rotation in the log folder of the user
(`MARUVAN_LOG_DIR` in tests): never log a request, addresses of saved pages have a secret.

## The pages

`ui/` — the pages of `maruvan serve` (ADR-0040): React and TypeScript, Vite, Biome, npm packages
only from `package-lock.json` (`npm ci --ignore-scripts`, Node.js 24+). Seven screens in
`src/screens/` (`Storage.tsx` is the disk space, counted by `serve/usages.py` in a thread, one count at a time; `Monitoring.tsx` has the schedules, with `src/components/schedule.tsx`, and the
notifications, with `src/components/notices.tsx`; `Project.tsx` has the rules of `keep` in
`src/components/keep.tsx` and the tab `Settings.tsx`, whose form keeps only the edits of the user,
`src/change.ts`, and sends a merge patch), and the viewers `Feed.tsx` (a channel), `Files.tsx`
(folders and files, and the media library of a site), `Posts.tsx` (a site from its CMS), `Videos.tsx` and
`Package.tsx` (the job log and the WARC records, inside `Files.tsx` over the package: the tab
"Capture files") on the long list of `src/components/stream.tsx` with the fields of
`src/components/filter.tsx` (tests in `tests/test_ui_feed.py`, `tests/test_ui_files.py`,
`tests/test_ui_posts.py` and `tests/test_ui_package.py`).

`Save.tsx` takes one link or a list, `Batch.tsx` is the table of a list, and `Choice.tsx` the card of one link,
also of one in a list (`FromList`). What the page makes of links without React is in `src/links.ts`
(`ui/tests/links.test.ts`); `src/batch.ts` keeps what the user chose and makes the projects, one after another,
apart from the screen, so both go on behind another one. A key of a text must not end in `_one`, `_other` and the
like unless it is a plural form.

`src/drop.ts` has the dropped files apart from a screen too, and `src/components/drop.tsx` the area over the page and the cards of
`Save.tsx`. The files are announced again at **Import**, so an upload that the server has forgotten does no harm.

`Search.tsx` is the search, `src/components/quick.tsx` the quick command `Ctrl/Cmd+K`; every text is
in `src/locales/`, one file for each of the five languages (raw text in JSX is a lint error),
Armenian numbers and dates in `src/armenian.ts`, because Chrome has none; `src/api/schema.ts` is
generated by `scripts/gen_api_types.py`.

After a change run `npm run build` and commit `serve/ui/`: `tests/test_ui.py` compares the digest of
the sources, the types and the languages. `tests/test_ui_browser.py` goes the way of the user in a
real browser (AC-23) and runs axe-core. A new npm package needs a license of the allow-list
(`scripts/check_licenses.py` reads `serve/ui/licenses.txt`) and the user's yes.
