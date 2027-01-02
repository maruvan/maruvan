# Maruvan documentation

[Русская версия](ru/README.md)

Maruvan saves websites, Telegram channels, wikis, file storages, mail and account exports
into open formats (WARC/WACZ, BagIt, JSON). This is the home of its documentation.

The documentation follows release `0.6.0`. Features that are not released yet are marked
**Planned** with the release they belong to; the [roadmap](roadmap.md) lists them all.

## Where to start

| I want to… | Read |
|---|---|
| Install Maruvan and save my first resource | [Installation](getting-started/installation.md), then [Quickstart](getting-started/quickstart.md) |
| Save a particular kind of resource | [Guides](guides/README.md) |
| Work in a browser window instead of a terminal | [The interface in the browser](guides/interface.md) |
| Look up a command, an option or a field | [Reference](reference/README.md) |
| Understand how Maruvan thinks about resources and archives | [Concepts](#concepts) |
| Connect Maruvan to Claude, Codex, Kimi, MiniMax, ZCode or another AI agent | [Connect Maruvan to AI agents](guides/ai-agents.md) |
| Drive Maruvan from a script, CI or an AI agent | [Automation and AI agents](guides/automation-and-agents.md), [Machine interface](reference/machine-interface.md) |
| Fix a bug, add a strategy or write a plugin | [Development](development/README.md) |
| Know what comes next | [Roadmap](roadmap.md) |

## Sections

### Getting started

- [Installation](getting-started/installation.md) — Python, `pip`, `uv`, optional browser
  support, external tools, the agent skill.
- [Quickstart](getting-started/quickstart.md) — from a link to an archive package and a WACZ
  file in five steps.

### Guides

Task-oriented pages, one per kind of source. Each says which strategy to choose, shows a
project file, the options that matter and what ends up in the package.

- [The interface in the browser](guides/interface.md) — `maruvan serve`: from a link to a
  capture you can open, without commands (new in 0.3)
- [Websites and web pages](guides/websites.md) — `web.site.http`, `web.site.browser`, `web.site.browsertrix`, `web.page.browser`,
  `cms.wordpress.api`, `cms.wordpress.hybrid`
- [RSS and Atom feeds, podcasts](guides/feeds.md) — `feed.rss` (new in 0.7)
- [Videos, channels and playlists](guides/video.md) — `video.ytdlp` (new in 0.7)
- [Telegram channels](guides/telegram.md) — `telegram.channel.preview`
- [Wikis](guides/wikis.md) — MediaWiki, DokuWiki, Confluence, XWiki, Wiki.js
- [Files, FTP, S3 and cloud drives](guides/files-and-storage.md) — `file.http`, `storage.ftp`,
  `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`,
  `cloud.gdrive.public`
- [Local imports: Google Takeout, mail, web archives, mirrors, Telegram, wparc and ydiskarc](guides/local-imports.md) —
  `import.google.takeout`, `import.mail`, and new in 0.7 `import.warc`, `import.mirror`, `import.telegram_desktop`, `import.wparc` and `import.ydiskarc`
- [Logins and client certificates](guides/logins-and-certificates.md) — browser profiles,
  TLS client certificates, WordPress application passwords, API keys
- [Interrupted and large captures](guides/large-captures.md) — resume, limits, the crawl
  queue, where big files go
- [View and export](guides/export.md) — `maruvan view`, WACZ, BagIt ZIP, JSON Lines, CSV, a static HTML view
- [Automation and AI agents](guides/automation-and-agents.md) — cron, CI, JSON output,
  exit codes, the agent skill
- [Connect Maruvan to AI agents](guides/ai-agents.md) — the skill, the MCP server and the
  plugin in Claude Code, Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI
  and other agents

### Concepts

- [How Maruvan works](concepts/how-it-works.md) — resources, detection, strategies,
  projects, captures, storage.
- [The capture package](concepts/capture-package.md) — BagIt, WACZ layout, provenance
  manifest, entities.
- [Safety and ethics](concepts/safety-and-ethics.md) — politeness to sources, `robots.txt`,
  secrets, what Maruvan refuses to do.

### Reference

- [Command line](reference/cli.md) — every `maruvan` command and option.
- [Project file](reference/project-file.md) — the fields of `project.yaml`.
- [Strategies](reference/strategies.md) — every strategy and its options (generated).
- [Machine interface](reference/machine-interface.md) — JSON output, events, exit codes,
  `describe`, JSON Schemas.
- [Storage and environment](reference/storage-and-environment.md) — storage layout,
  default folders, environment variables.

### Development

- [Contributing](development/README.md) — set up, checks, how changes are made.
- [Architecture](development/architecture.md) — packages, the run flow, extension points.
- [Writing a strategy](development/writing-a-strategy.md) — the plugin API by example.
- [Testing](development/testing.md) — local servers, fixtures, rules for tests.
- [Documentation](development/documentation.md) — how these pages are organized and kept
  up to date.
- [Releasing](development/releasing.md) — version bump, checks, publishing on PyPI.
- [Telegram check on a real account](development/telegram-live-check.md) — the manual
  check of `telegram.channel.mtproto` (AC-08).

### Design documents (in Russian)

The product design is written in Russian. These documents describe the target product,
not only what is built today.

| Document | Contents |
|---|---|
| [Concept](01-concept.md) | Problem, audience, key idea, principles, product forms, risks, roadmap |
| [Technical specification](02-technical-specification.md) | Architecture, data model, requirements with IDs (`FR-…`, `NFR-…`), priorities and releases, API, CLI, plugins, acceptance |
| [Strategy catalog](03-strategies.md) | Detailed specifications of archiving strategies and CMS crawl profiles |
| [Architecture decisions](adr/README.md) | ADRs: license, crawling, `robots.txt`, project format, credentials, agents and more |
| [Ruarxive tools](tools/README.md) | Common contract and specifications of ljarc, oaiarc, waybackarc, iiifarc |
| [Research](research/wpull-grab-site.md) | Crawl features of wpull and grab-site |
| [Research: light browsers](research/light-browsers.md) | Obscura and Lightpanda instead of Chrome: two trials |

## Layout of this folder

```
docs/
├── README.md              this page
├── getting-started/       installation and the first capture
├── guides/                how-to pages by kind of source and by task
├── concepts/              explanations: model, package format, safety
├── reference/             exact facts: CLI, project file, strategies, machine interface
├── development/           for contributors and plugin authors
├── roadmap.md             what is built and what is planned
├── ru/                    Russian translation of this documentation, same paths
├── 01-concept.md          design documents (Russian)
├── 02-technical-specification.md
├── 03-strategies.md
├── adr/                   architecture decision records (Russian)
├── tools/                 specifications of Ruarxive tools (Russian)
└── research/              background research (Russian)
```

How to add or change a page: [Documentation](development/documentation.md).
