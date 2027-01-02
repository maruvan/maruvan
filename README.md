# Maruvan

[Русская версия](README.ru.md)

> *Sinome maruvan ar Hildinyar tenn' Ambar-metta* —
> "Here I and my heirs shall abide until the end of the world."

**Maruvan** (Quenya for "I will abide") is an open tool for saving digital resources for
offline use and long-term keeping: websites and single pages, Telegram channels, wikis,
FTP servers, S3 buckets and cloud shares, mail archives and account exports.

It is a modern take on Offline Explorer and HTTrack, built around one idea: **understand
what is behind a link, then pick the right way to save it.** A wiki is better saved through
its API with the full page history than as a pile of HTML; a public Telegram channel is
better saved as a feed of messages with media than as a web crawl. Maruvan recognizes the
resource, offers the strategies that fit, recommends one and explains the trade-offs. The
choice stays with you.

Everything Maruvan saves goes into open formats — WARC/WACZ, BagIt, JSON Lines and plain
files — so the archive stays usable, verifiable and depositable without Maruvan itself.

```bash
maruvan project new https://example.org/ --policy recommended -o project.yaml
```

```bash
maruvan run project.yaml
```

> **Status: early development.** The `maruvan` command line tool works today with
> 19 built-in strategies, and so does the agent skill. The MCP server and the Claude Code
> plugin came with 0.2, the interface in the browser with 0.3, its viewers and the search in
> documents with 0.4, schedules and what changed at the source with 0.5, websites that JavaScript
> builds with 0.6. See the
> [roadmap](docs/roadmap.md). Formats and options may still change before 1.0.

![The Save screen: a link to a wiki is recognized as MediaWiki, and two ways to save it are offered with their pros, cons and estimates; the API is recommended](docs/images/interface-save.png)

*`maruvan serve`: a link is recognized, and the ways to save it are compared.*

## Key features

### Resource-aware detection

`maruvan detect` looks at a link with a few light requests and tells what is behind it:
a file, a website or a page, a WordPress site (with a size estimate from its REST API), a
MediaWiki, DokuWiki, Confluence, XWiki or Wiki.js wiki, a public Telegram channel, post or
account, an RSS or Atom feed, a video, a channel or a playlist of a video site, an FTP server, a public S3 bucket, a Nextcloud or ownCloud share, a public Yandex
Disk folder or a Google Drive link. For each candidate it lists the installed strategies
that can save it and marks the recommended one. It never silently picks a strategy when
several fit: without `--policy recommended` an ambiguous choice is an explicit error.

### Projects as files

Every export is a **project** described in a `project.yaml` file: what to save, which
strategy with which options, network settings and credentials references. Project files
are versioned and checked against a JSON Schema, with errors pointing at the line and
field. `maruvan project new URL` drafts one from detection. Project files can live in a
git repository of an archiving campaign and run anywhere: on a laptop, a server, from cron
or CI. Values like `${MARUVAN_PROXY:-}` come from the environment, and secrets are never
allowed in the file.

### Archive packages you can trust

Each run produces a new, immutable **capture**: a valid BagIt 1.0 package with SHA-256
manifests, a provenance manifest `maruvan.json` (what, when, which strategy and version,
which options), a copy of the project file and a human-readable `README.txt`. Web captures
are laid out as WACZ inside the package (CDXJ index, `pages.jsonl`, `datapackage.json`) and
normalized entities go to JSON Lines. A capture is written to a `.partial` folder and
becomes final with an atomic rename, so a half-written package never looks complete.

### Resume after any interruption

Long captures survive Ctrl+C, `SIGTERM` and even `kill -9`: run the same
`maruvan run` again and resumable strategies continue where they stopped. WARC files are
never appended to after a restart, and a broken WARC tail is cut cleanly. `--fresh` starts
over; `maruvan captures queue` shows the crawl queue to spot a crawler trap.

### Strategies for many kinds of sources

| Source | Strategy | What you get |
|---|---|---|
| Website without JavaScript | `web.site.http` | HTTP crawl into WARC with a WACZ layout: sitemaps, scopes, trap guards, deduplication |
| Website built by JavaScript | `web.site.browser` | The same crawl in an installed Chrome or Edge: every page is opened, runs its scripts and is scrolled |
| Large JavaScript website | `web.site.browsertrix` | A crawl with Browsertrix Crawler in a container of Docker or Podman, for tens of thousands of pages (since 0.7) |
| Page that needs a browser | `web.page.browser` | Recording in an installed Chrome or Edge: lazy loading, scrolling, media, screenshot, optional PDF and DOM snapshot |
| File by URL | `file.http` | The file with its HTTP exchange in WARC and a SHA-256 check |
| Public Telegram channel | `telegram.channel.preview` | Messages, media and a web copy from `t.me/s/`, without a Telegram account |
| Telegram channel, group or chat | `telegram.channel.mtproto` | Full history, comments and media of any size through your own account, logged in once with `maruvan auth login telegram` |
| MediaWiki | `wiki.mediawiki.api` | Pages with history, uploaded files, an XML dump that MediaWiki can import |
| DokuWiki | `wiki.dokuwiki.api` | Page sources with old revisions and media files |
| Confluence | `wiki.confluence.api` | Pages and blog posts with versions, comments and attachments (Server, Data Center, Cloud) |
| XWiki | `wiki.xwiki.api` | Pages with source and versions, attachments, objects |
| Wiki.js | `wiki.wikijs.graphql` | Pages, comments and assets through GraphQL |
| WordPress | `cms.wordpress.api` | Posts, pages, comments, media, authors and taxonomies through the REST API, with the wparc tool |
| WordPress, data and pages | `cms.wordpress.hybrid` | The same data and a web copy of every post and page in one capture (since 0.7) |
| RSS or Atom feed, podcast | `feed.rss` | Entries with their text, episodes and other attached files, older pages of the feed (since 0.7) |
| Video, channel, playlist: YouTube, VK Video, RuTube and other sites | `video.ytdlp` | Videos with covers, subtitles, descriptions and comments, through yt-dlp (since 0.7) |
| Anonymous FTP | `storage.ftp` | Listings and files in WARC with `ftp://` addresses, legacy file name encodings |
| Public S3 bucket | `storage.s3.public` | Objects of S3, MinIO or Yandex Object Storage, MD5 checked against the ETag |
| Nextcloud or ownCloud share | `cloud.nextcloud.public` | Files of a public share over WebDAV, server checksums verified |
| Public Yandex Disk file or folder | `cloud.yandex_disk.public` | Files in their folder structure, with the ydiskarc tool; size, MD5 and SHA-256 checked against the API |
| Google Drive shared by link | `cloud.gdrive.public` | Folders, files and Google documents exported to DOCX, XLSX, PPTX and PDF; with an API key, complete listings and checked checksums |
| Web archives of other programs: WARC, WACZ | `import.warc` | The records unchanged, an index, pages and documents for the search; `maruvan import site.wacz` (since 0.7) |
| Mirror of a website by HTTrack or wget | `import.mirror` | The files with checksums and their original addresses, pages and documents for the search; `maruvan import ~/mirrors/example.org` (since 0.7) |
| Telegram Desktop export (JSON) | `import.telegram_desktop` | Messages, files and authors of a chat, the original `result.json`; `maruvan import ChatExport_2026-12-30` (since 0.7) |
| Output of wparc or ydiskarc | `import.wparc`, `import.ydiskarc` | What these tools saved without Maruvan: records, media and files, with the checksums of Yandex Disk compared; `maruvan import blog.example.org` (since 0.7) |
| Google Takeout export | `import.google.takeout` | Files by service with checksums, Google Photos metadata |
| Mail archives | `import.mail` | mbox, EML, EMLX, Maildir and PST: each message as EML, threads and attachments as entities |

The full list of options: [strategy reference](docs/reference/strategies.md).

### A careful web crawler

`web.site.http` brings the crawl rules of wpull and grab-site: `robots.txt` policy and
`Crawl-delay`, page/prefix/host/domain scopes, sitemaps, include and exclude rules, ignore
sets against known traps, query-variant limits, session ID stripping, duplicate page
detection, page requisites from other hosts, URLs found in JavaScript, legacy encodings
such as windows-1251, file type filters, cut-off for endless streams, deferred retries,
`revisit` records for repeated payloads and a pause when memory runs low.

### Logins without handing over passwords

`maruvan auth login browser` opens a visible browser with a separate profile; you log in
yourself and Maruvan never sees the password. TLS client certificates are added with
`maruvan auth add client_cert` and sent only to the hosts they are bound to. Since 0.2,
a WordPress application password or a Google API key is kept in
the keyring of your system, the cookies of a login come from a `cookies.txt` file of your
browser, and each goes only to the sites you named. Projects refer to credentials by name
(`browser_profile:main`, `client_cert:portal`, `cookies:forum`, `app_password:blog`,
`api_key:drive`), and captures that use them mask cookies in WARC.

### Polite and safe by default

Safety lives in the tool, not in instructions: at most 2 requests per second and
2 connections per host by default, backing off on `429` and `503` and honoring
`Retry-After`, an honest `User-Agent`, `robots.txt` respected for pages, secrets masked in
URLs, logs, WARC and manifests. Maruvan does not bypass paywalls, CAPTCHAs or other
protections.

### Network control

Per-project HTTP(S) proxy, `User-Agent`, custom CA bundle, timeouts, extra
request headers, a host-to-IP override for sites whose domain has lapsed, a local bind
address and IP family, and random jitter between requests.

### An interface in your browser

`maruvan serve` (since 0.3) opens a page on your own computer: paste a link, or since 0.7 a list
of them, choose how to save it, follow the capture and open it without a network. It works with the same projects and
the same storage as the commands, in English, Russian and, since 0.4, Armenian, French
and German, from the keyboard too, and asks nothing of other hosts.

Since 0.4 a Telegram channel opens as a feed, a folder as a file manager and a WordPress site
as its posts and pages. One search looks through everything that is saved, the text of PDF,
DOCX and ODT files included, and opens a result at its place. See
[The interface in the browser](docs/guides/interface.md).

![The page of a project: a saved website is open inside the interface, with its captures and details in the other tabs](docs/images/interface-capture.png)

*A saved website, opened from the archive without a network.*

![The Search screen: the word lamp is found in a PDF with its page, in a blog post and in messages of a channel; on the left are the numbers of results by kind, type of file, project and platform](docs/images/interface-search.png)

*One search over everything that is saved: a PDF, a blog, a channel.*

### Keep watch on a source

Since 0.5 a project runs by itself, while `maruvan worker` or `maruvan serve` runs:

```bash
maruvan schedule set example-org --every 1d --incremental
```

Every new capture is compared with the earlier ones: Maruvan says what is new, changed and gone at
the source, and calls a page gone only when the source confirms it. `maruvan captures diff` and the tab
**Changes** show the words that differ. An incremental capture downloads only what changed, full captures
share the files that did not, and rules say how many captures stay. A template gives a new project its
schedule at once, such as `maruvan project new URL --template site-weekly`. See
[Run on a schedule](docs/guides/automation-and-agents.md#run-on-a-schedule).

![The tab Changes of a project: two captures of a website are compared, and in the changed page the words that went and came are marked](docs/images/interface-changes.png)

*What changed on a website between two captures.*

### Export and offline view

`maruvan view` opens a capture in your browser without a network (since 0.3): a saved
website as a site, with a searchable list of its pages, anything else as a static HTML view.

`maruvan export` turns a capture into:

- a **WACZ** file of the web part (passes `wacz validate` and opens in ReplayWeb.page);
- a **BagIt ZIP** of the whole package;
- **JSON Lines** or **CSV** of the normalized entities;
- a **static HTML view**: a folder or a ZIP with `index.html` that opens in any browser
  without Maruvan and without network access. Telegram feeds, mail, wiki pages and file
  listings of FTP, S3, Nextcloud and Takeout come with local copies of their media. The view
  runs no scripts and loads nothing from other hosts.

Captures made with credentials and imports of mail and Google Takeout are exported with a
warning about personal data of other people. `maruvan cite` prints a citation line of a
capture with the SHA-256 of its manifest, as text, BibTeX or CSL-JSON.

### Built for scripts and AI agents

Every command supports `--json`, exit codes are stable and documented, and
`maruvan run --progress json` streams machine-readable events. `maruvan describe --json`
tells an agent or a script everything about the installation: strategies with their option
schemas and availability, external tools, project formats, exit codes, event types,
defaults and schemas. The JSON Schemas of all formats are published as the
`maruvan-schemas` package.

The **agent skill** in [`integrations/agent/skill/`](integrations/agent/skill/SKILL.md)
teaches Claude and other agents that support Agent Skills to archive on request in plain
words: recognize the link, show the options and the estimate, wait for a yes, run the
capture and report what was saved. The skill reads strategies from `describe` instead of
listing them, and tests keep it in step with the CLI. How to connect Claude Code, Claude
Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI and other agents:
[Connect Maruvan to AI agents](docs/guides/ai-agents.md).

### External tools

Some strategies run proven tools as separate programs: `readpst` for Outlook PST files,
`wparc` for the WordPress REST API, `ydiskarc` for Yandex Disk, `yt-dlp` for videos, Browsertrix Crawler in a
container of Docker or Podman for large JavaScript sites. `maruvan tools status`
shows which tools are installed, their versions and which strategies use them. Maruvan
never installs a tool by itself; it prints how to install it, `maruvan tools install` installs
a Python tool or downloads an image when you ask, and a strategy whose required tool is missing does not start.

### Extensible

Strategies, detectors and external tools are Python plugins registered through the
`maruvan.strategies`, `maruvan.detectors` and `maruvan.tools` entry points. All built-in strategies use the same plugin API
(version 0.3, not stable yet).

## Quick start

Maruvan needs Python 3.12 or newer. Install it from PyPI:

```bash
uv tool install maruvan
```

`pipx install maruvan` and `pip install maruvan` work too. Extras, a checkout and the
external tools: [Installation](docs/getting-started/installation.md).

Recognize a resource and draft a project:

```bash
maruvan detect https://example.org/
```

```bash
maruvan project new https://example.org/ --policy recommended --name example-org -o project.yaml
```

Check the plan and the estimate, then run it:

```bash
maruvan run project.yaml --dry-run
```

```bash
maruvan run project.yaml
```

List the captures and export the latest one as WACZ:

```bash
maruvan captures list example-org
```

```bash
maruvan export example-org --format wacz -o example.wacz
```

Or as a static HTML view to open in a browser:

```bash
maruvan export example-org --format html -o example-view
```

To let Claude Code do all of this on request, install the agent skill:

```bash
cp -r integrations/agent/skill ~/.claude/skills/maruvan
```

Recording pages in a browser needs Playwright and an installed Chrome or Edge:
see [installation](docs/getting-started/installation.md). The full walk-through is in the
[quickstart](docs/getting-started/quickstart.md).

## Documentation

The documentation is also [in Russian](docs/ru/README.md).

| | |
|---|---|
| [Documentation home](docs/README.md) | Map of all documentation |
| [Getting started](docs/getting-started/installation.md) | Installation and the first capture |
| [Guides](docs/guides/README.md) | The interface, websites, Telegram, wikis, file storages, imports, logins, large captures, export, automation |
| [Concepts](docs/concepts/how-it-works.md) | How Maruvan works, the capture package, safety and ethics |
| [Reference](docs/reference/README.md) | CLI, project file, strategies, machine interface, storage |
| [Development](docs/development/README.md) | Architecture, writing a strategy, testing, documentation |
| [Roadmap](docs/roadmap.md) | What is built and what comes next |

The product design — concept, technical specification, strategy catalog and architecture
decision records — is written in Russian and listed on the
[documentation home](docs/README.md#design-documents-in-russian).

## Roadmap

| Release | Focus |
|---|---|
| **0.1** | The `maruvan` CLI and the agent skill: detection, projects, strategies for websites, pages, Telegram, wikis, storages, imports; export and a static HTML view |
| **0.2** | MCP server and Claude Code plugin, job queue, search, secrets in the OS keyring, trash, checks and moves of the archive |
| **0.3** | An interface in the browser on your own computer: from a link to a saved capture you can open |
| **0.4** | Viewers for feeds, files and posts; search in the text of pages and PDF |
| **0.5** | Schedules, incremental captures, comparison of captures |
| **0.6** | Websites that JavaScript builds, crawled in a browser; captures that keep what is saved when something fails |
| **0.7** | New sources: video, RSS, WARC and Telegram Desktop imports, WordPress with a web copy |
| **0.8** | Desktop app with an installer, Docker image |
| **0.9** | Optional LLM features with your own key |
| **0.10** | Social networks and more clouds |
| **1.0** | Stable plugin API, multi-user server mode, signed WACZ and timestamps |

Details: [roadmap](docs/roadmap.md).

## Development

You need [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```bash
uv sync
```

```bash
uv run pytest
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Rules for contributors are in [CONTRIBUTING.md](CONTRIBUTING.md) and
[docs/development](docs/development/README.md); rules for AI coding agents are in
[CLAUDE.md](CLAUDE.md).

## License

Maruvan is dual-licensed under `MIT OR Apache-2.0`: see [LICENSE-MIT](LICENSE-MIT) and
[LICENSE-APACHE](LICENSE-APACHE). Copyleft tools are used only as separate programs
([ADR-0001](docs/adr/0001-license.md)). The optional package `maruvan-replay` holds
[ReplayWeb.page](https://github.com/webrecorder/replayweb.page), unmodified, under
AGPL-3.0-or-later ([ADR-0038](docs/adr/0038-local-view.md)).
