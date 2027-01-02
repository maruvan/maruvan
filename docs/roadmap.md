# Roadmap

[Русская версия](ru/roadmap.md)

What Maruvan can do today and what comes next. The order of releases follows
[ADR-0015](adr/0015-cli-first.md), [ADR-0037](adr/0037-smaller-releases.md) and
[ADR-0057](adr/0057-release-0-6-scope.md): the command
line and AI agents first, the graphical interface later, one finished subject per release. The authoritative plan, with requirement IDs and priorities, is the
[technical specification](02-technical-specification.md) and the
[concept](01-concept.md#14-дорожная-карта) (both in Russian).

Last updated: 2027-01-01, release `0.6.0`.

## Built so far

Release 0.6.0 (2027-01-01, see the [changelog](../CHANGELOG.md)). What 0.6 added is under
[0.6](#06--javascript-sites-and-reliable-captures), what 0.5 added under
[0.5](#05--monitoring), what 0.4 added under [0.4](#04--viewers-and-search), what 0.3 added under
[0.3](#03--an-interface-to-save-and-view), what 0.2 added under
[0.2](#02--agents-and-the-archive); this is what the 0.1 releases brought:

- **CLI**: `version`, `describe`, `detect`, `project new|validate|export|import`, `run`,
  `captures list|show|queue`, `verify`, `export`, `auth login|add|list|logout`,
  `tools status`;
  `--json` everywhere, stable exit codes, a JSON event stream. See
  [Command line](reference/cli.md).
- **Agent skill** for Claude and other agents in `integrations/agent/skill/`, with test
  requests for its acceptance ([ADR-0014](adr/0014-agent-integration.md)). See
  [Automation and AI agents](guides/automation-and-agents.md#the-agent-skill).
- **Detection** of files, websites and pages, WordPress (with a size estimate), MediaWiki,
  DokuWiki, Confluence, XWiki, Wiki.js, Telegram channels, posts and accounts, FTP, S3
  buckets, Nextcloud and ownCloud shares, Yandex Disk and Google Drive links.
- **Project files** 1.0 and 1.1 with schema validation, environment variables and
  registration in the storage. `maruvan run` takes a file, a folder of project files or
  the name of a registered project; a folder above the confirmation thresholds needs
  `--yes`. Batch mode: `project new --from-file` creates one project per link of a TXT,
  CSV or bookmarks list, with the `recommended`, `warc-only` or `ask` policy.
- **Capture packages**: BagIt 1.0 with a WACZ layout for web data, provenance manifest,
  normalized entities, atomic finalization with every file synced to disk, resume after
  interruption; `file.http` continues a broken download with HTTP `Range`. `maruvan verify`
  checks packages against their manifests.
- **Crawls** of whole sites with `web.site.http`: content first with `goal` and `priority`,
  so a crawl stopped by a limit keeps more pages and documents; a site that stops answering
  is waited for up to `max_host_outage`, and an interrupted crawl keeps its queue.
- **Strategies**: `web.site.http`, `web.page.browser`, `file.http`, `cms.wordpress.api`,
  `telegram.channel.preview`, `telegram.channel.mtproto`, `wiki.mediawiki.api`, `wiki.dokuwiki.api`,
  `wiki.confluence.api`, `wiki.xwiki.api`, `wiki.wikijs.graphql`, `storage.ftp`,
  `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`,
  `cloud.gdrive.public`, `import.google.takeout`, `import.mail`.
  See [Strategies](reference/strategies.md).
- **Credentials**: browser profiles with a login, TLS client certificates, Telegram
  sessions, and WordPress application passwords and API keys from the environment.
- **Network**: rate limits, `robots.txt` policy, HTTP and SOCKS5 proxies, TLS settings,
  saving sites with a broken certificate (`--no-tls-verify`), timeouts, extra headers,
  host overrides, bind address, jitter, cookie masking.
- **Export**: WACZ, BagIt ZIP, JSON Lines, CSV and a static HTML view that opens without
  Maruvan; a warning about personal data before exports that may hold it.
- **External tools**: an adapter that runs `readpst`, `wparc` and `ydiskarc` as separate
  programs, checks their versions and reports them in `maruvan tools status` and `describe`.

## 0.1 — CLI and agent skill

The scope of 0.1 is set by [ADR-0022](adr/0022-release-0-1-scope.md) and
[ADR-0023](adr/0023-release-0-1-known-limits.md) (in Russian). The 0.1 releases are published
on [PyPI](https://pypi.org/project/maruvan/) (`uv tool install maruvan`); the maintainers
still:

- **install it on clean machines**: Windows, macOS and Linux;
- **check Telegram with an account** on a real test account, with the project's own
  `api_id` for official builds ([ADR-0003](adr/0003-telegram-client.md)). Deferred: on
  2026-12-03 my.telegram.org did not issue API keys, so 0.1 ships with
  `telegram.channel.mtproto` checked against a simulated Telegram only
  ([ADR-0025](adr/0025-telegram-live-check-after-0-1-0.md)). The steps are in
  [Telegram check on a real account](development/telegram-live-check.md); fixes go into
  0.1.x.

Known limits of 0.1: no pause (stop with Ctrl+C, run again to continue a resumable
capture), no trash for deleted captures, a new `name` makes a new project folder, each
process keeps its own rate limit, the project `limits` section is not applied yet (use the
limits of the strategy options), and crawls of about a million URLs are not guaranteed.

## 0.2 — agents and the archive

Released as 0.2.0 on 2026-12-23. New since 0.1:

- **MCP server** `maruvan mcp` over stdio, or over HTTP on a local address with a token
  of the run ([ADR-0028](adr/0028-mcp-server.md)): describe, detect, projects, dry runs
  and captures as jobs after the user's confirmation, verify and export. See
  [MCP server](reference/mcp.md).
- **Claude Code plugin** `maruvan` ([ADR-0029](adr/0029-claude-code-plugin.md)): the skill,
  the MCP server and the `/maruvan:archive`, `/maruvan:archive-status` and
  `/maruvan:archive-search` commands. See
  [automation and agents](guides/automation-and-agents.md#the-claude-code-plugin).
- **Search** within the captures ([ADR-0030](adr/0030-search-index-fts5.md)):
  `maruvan search` and the `search` and `get_entity` tools of the MCP server. Russian and
  English word forms, phrases, exclusions; a search index in the storage that follows
  the captures, rebuilt on request by `maruvan reindex`. See
  [Command line](reference/cli.md#maruvan-search).
- **Citation lines** of captures: `maruvan cite` as text, BibTeX or CSL-JSON, with the
  SHA-256 of the manifest. See [Command line](reference/cli.md#maruvan-cite).
- **Secret headers**: `network.mask_headers` masks more headers in WARC and the package
  (project format 1.2). See
  [Logins and certificates](guides/logins-and-certificates.md#secret-headers).
- **Strategy choice in the terminal**: `project new` shows a choice card and asks when
  several strategies apply. See
  [Command line](reference/cli.md#choosing-in-the-terminal).
- **Detection** on the network of the capture: `detect --proxy` and `project new --proxy`,
  the per-host rate and `Retry-After` of a capture, the proxy and User-Agent of the project.
  Short links are matched where they lead, and the same candidate from several detectors
  keeps the evidence of all. See [Command line](reference/cli.md#through-a-proxy).
- A **skill archive for Claude.ai** and the Claude API
  ([ADR-0031](adr/0031-skill-archive.md)): `scripts/build_skill_archive.py` builds the ZIP;
  the skill knows how to work in a hosted sandbox. See
  [AI agents](guides/ai-agents.md#claudeai).
- A **catalog** of the storage, `maruvan.db` ([ADR-0032](adr/0032-catalog-and-jobs.md)):
  projects, captures and jobs. Every registered run is a job: `maruvan jobs list`, `show`
  and `cancel`; `maruvan reindex` builds the catalog again. A daily backup keeps the
  history of jobs, and a damaged catalog is restored from it. See
  [Command line](reference/cli.md#maruvan-jobs-list) and
  [Storage and environment](reference/storage-and-environment.md#layout).
- A persistent **job queue**: `maruvan run --queue` and `maruvan worker` with one limit
  over all workers, `maruvan jobs watch`. See [Command line](reference/cli.md#maruvan-worker).
- The **MCP server's jobs in the catalog**: a capture over the limit waits in the queue,
  `list_jobs` and `job_status` show the jobs of the storage and outlive the server. See
  [MCP server](reference/mcp.md#jobs).
- A **job log in the package**: `data/logs/maruvan.jsonl` with the events of the runs,
  secrets masked. See
  [Machine interface](reference/machine-interface.md#the-job-log-in-the-package).
- **One rate per host** for all captures of the computer: workers, MCP servers and
  terminals take turns for a host. See
  [Storage and environment](reference/storage-and-environment.md).
- The project **`limits` section** for every strategy; a capture stopped by a limit
  waits as `awaiting_input`. See [Project file](reference/project-file.md#limits).
- **Installing external tools**: `maruvan tools install` and `tools update` put Python tools
  into uv environments of the managed folder, after a confirmation. See
  [Command line](reference/cli.md#maruvan-tools-install).
- **Pause and resume of jobs**: `maruvan jobs pause` and `jobs resume`, and
  `jobs cancel --discard` sends the partial capture to the trash. See
  [Command line](reference/cli.md#maruvan-jobs-pause).
- **Monthly integrity checks**: `maruvan worker`, or `maruvan verify --due` from cron,
  compares every capture with its checksums and warns about damage. See
  [Automation](guides/automation-and-agents.md#check-captures-every-month).
- **Annotations and read-only packages**: `maruvan annotations` keeps remarks about
  projects, captures and entities beside the archive and exports them to a file of their
  own; the files of a finished package lose the write permission. See
  [Command line](reference/cli.md#maruvan-annotations-add).
- **A storage of your choice**: `maruvan storage use` picks the folder once,
  `maruvan storage move` moves it to another disk with a checked copy, and captures wait
  when that disk is not connected. See
  [Storage and environment](reference/storage-and-environment.md#storage-root).
- **Secrets bound to sites**: an application password or an API key goes only to the hosts
  named with `maruvan auth add`, whatever a project file says. See
  [Logins](guides/logins-and-certificates.md#where-a-secret-may-go).
- **Importing captures** of another computer: `maruvan import` checks the BagIt ZIP of an
  export, or a copied capture folder, and puts the capture into the project with its id. See
  [Command line](reference/cli.md#maruvan-import).
- **Renaming projects**: `maruvan project rename` keeps the id and the captures, and a
  file with the old name stops with the new one. See
  [Command line](reference/cli.md#maruvan-project-rename).
- A **trash**: `maruvan captures delete` and `project delete` move to `trash/`,
  `trash restore` brings back, and only `trash empty` deletes for good, after a
  confirmation. See [Command line](reference/cli.md#maruvan-trash-list).
- **Plugin API versions and permissions**: a plugin names the API it is written for and
  what it does; an incompatible one is disabled with the reason, and a strategy gets only
  the kinds of credentials it declares. See
  [Command line](reference/cli.md#maruvan-plugins-list).
- **Free disk space**: the dry run compares its estimate with the disk, and a capture
  pauses while the disk is below a reserve of max(5 GB, 5%). See
  [Large captures](guides/large-captures.md#a-disk-that-runs-low).
- **A recommendation by criteria**: strategies are ranked by completeness, access,
  reliability and speed, with pros and cons in English and Russian and an estimate of
  requests and time. See
  [How Maruvan works](concepts/how-it-works.md#strategies-and-the-recommendation).
- **Secrets in the OS keyring**: application passwords, API keys and the passphrases of
  certificate keys. See
  [Logins and client certificates](guides/logins-and-certificates.md#the-keyring-of-your-system).
- **Cookies of a login** from a `cookies.txt` file, for sites, files and wikis behind a login:
  they go only to the sites you name. See
  [Cookies from your browser](guides/logins-and-certificates.md#cookies-from-your-browser).
- **Rebuilding entities** of captures you already have: `maruvan normalize` reads their raw
  files with the current version, without the network, and leaves the packages as they are.
  It works for every built-in strategy. See
  [Command line](reference/cli.md#maruvan-normalize).
- **Blocks told apart**: a site that refuses a capture (HTTP 403, a block by country) stops
  it with exit code 7 and suggests a proxy, a crawl that is banned halfway keeps its queue,
  and a used-up API quota is an error of its own. See
  [Sites that block your network](guides/websites.md#sites-that-block-your-network).
- **Crawls of a million addresses** in about 100 MB of memory, to the end of the capture.
  See [Large captures](guides/large-captures.md#memory-of-a-large-crawl).
- **Captures that survive a kill at any moment**: a crawl that was killed and continued saves
  the same addresses as one that was not, and a capture killed while its package was being
  closed is only closed by the next run. See
  [Stop and resume](guides/large-captures.md#stop-and-resume).

## 0.3 — an interface to save and view

Released as 0.3.0 on 2026-12-24. From here on every release has one subject and finishes it; the
order after 0.4 may change.

- `maruvan serve` opens a page in your browser, on your own computer: paste a link, choose a
  strategy, watch the capture, find it in the library and open it. See
  [The interface in the browser](guides/interface.md).
- A saved site opens as a site, in the bundled ReplayWeb.page; the other captures open in the
  static view of `maruvan export --format html`.
- `maruvan view` opens one capture from the command line. See
  [View a capture](guides/export.md#view-a-capture).
- The agent skill saves the **sources of a text** as one collection, with a citation for each.
  See [Save the sources of a text](guides/automation-and-agents.md#save-the-sources-of-a-text).
- English and Russian, usable from the keyboard, no requests to other hosts.

## 0.4 — viewers and search

Released as 0.4.0 on 2026-12-25; 0.4.1 of the same day has only fixes.

- **A channel as a feed**, in the interface: messages from any date, albums, comments, search
  and filters, a gallery. See
  [Read a channel](guides/interface.md#read-a-channel).
- **A folder as a file manager**: a tree, a list and tiles, previews of pictures, PDF, text,
  Markdown and tables, checksums. See
  [Look through files](guides/interface.md#look-through-files).
- **A WordPress site as posts and pages**: filters by category, tag, author and date, search, comments,
  links that stay inside the capture, a media library. See
  [Read a blog](guides/interface.md#read-a-blog).
- **The files of a capture**: everything in the package with its checksums, the job log, and the
  records of the WARC files with their headers and contents. See
  [See what is on the disk](guides/interface.md#see-what-is-on-the-disk).
- **Search in everything**, in the interface: filters with counts, the fields `author:`, `site:` and
  `type:`, results that open at their place, **Ctrl/Cmd+K** to add or find.
  See [Search in everything](guides/interface.md#search-in-everything).
- **Search in the text of documents**: saved PDF, DOCX, ODT, TXT and Markdown files, those of websites
  included, with the page of a PDF. See [Text of documents](reference/cli.md#text-of-documents).
- **The interface in Armenian, French and German**, next to English and Russian. See
  [Language, theme and keyboard](guides/interface.md#language-theme-and-keyboard).
- Small pictures of the pages in the list of a browser recording, and the size of what a cancel
  throws away.

## 0.5 — monitoring

Released as 0.5.0 on 2026-12-29; 0.5.1 of the same day has only a fix.

- **Schedules**: a project runs by itself while `maruvan worker` or `maruvan serve` runs. See
  [Run on a schedule](guides/automation-and-agents.md#run-on-a-schedule).
- **What changed at the source**: what is new, changed and gone in each capture, two captures compared,
  a project at a date, earlier versions in the viewers. See
  [captures diff](reference/cli.md#maruvan-captures-diff) and
  [See what changed](guides/interface.md#see-what-changed).
- **Notifications** about changes and failed runs. See
  [Learn about changes](guides/automation-and-agents.md#learn-about-changes).
- **Rules for how many captures to keep**. See
  [Keep only some captures](guides/automation-and-agents.md#keep-only-some-captures).
- **Incremental captures** of websites, WordPress, wikis, files and folders (`maruvan run --incremental`).
  See [Only what changed](reference/cli.md#only-what-changed).
- **Files shared between captures**. See
  [Files that captures share](reference/storage-and-environment.md#files-that-captures-share).
- **Project templates**. See
  [Projects of one kind](guides/automation-and-agents.md#projects-of-one-kind).
- **Settings of a project in the interface**. See
  [Change the settings of a project](guides/interface.md#change-the-settings-of-a-project).

## 0.6 — JavaScript sites and reliable captures

Released as 0.6.0 on 2027-01-01. The other new sources that were planned for it moved to 0.7
([ADR-0057](adr/0057-release-0-6-scope.md)), and every later release has the next number.

- [Browser crawling of whole sites](guides/websites.md#crawl-a-website-in-a-browser-websitebrowser)
  (`web.site.browser`), recommended for sites that JavaScript builds.
- [One section of a site](guides/websites.md#one-section-of-a-site) as a project.
- **Captures that keep what is saved**: an interrupted capture stays when the source refuses a request, the
  connection breaks or the disk gets full, and the same command goes on with it. A capture that misses a part
  is not called complete.

## 0.7 — new sources

- [Browsertrix Crawler](guides/websites.md#crawl-a-large-site-with-browsertrix-crawler-websitebrowsertrix) for large JavaScript sites, in Docker or Podman (`web.site.browsertrix`) — done.
- [Crawl profiles](guides/websites.md#sites-of-a-content-management-system) for 23 content management systems and forums (`crawl_profile`) — done.
- [WordPress as data with a web copy](guides/websites.md#data-and-a-web-copy-cmswordpresshybrid) in one capture (`cms.wordpress.hybrid`) — done.
- [RSS and Atom feeds, podcasts](guides/feeds.md) with their episodes (`feed.rss`) — done.
- [Videos, channels and playlists](guides/video.md) through yt-dlp (`video.ytdlp`) — done.
- [Imports of WARC and WACZ](guides/local-imports.md#web-archives-importwarc), also of WARC files packed with xz (`import.warc`, `maruvan import`) — done.
- [Imports of mirrors of websites](guides/local-imports.md#mirrors-of-httrack-and-wget-importmirror) that HTTrack and wget made (`import.mirror`, `maruvan import`) — done.
- [Imports of Telegram Desktop exports](guides/local-imports.md#telegram-importtelegram_desktop), a folder or a ZIP file (`import.telegram_desktop`, `maruvan import`) — done.
- [Imports of the output of wparc and ydiskarc](guides/local-imports.md#output-of-wparc-and-ydiskarc-importwparc-importydiskarc) (`import.wparc`, `import.ydiskarc`, `maruvan import`) — done.
- [Lists of links in the interface](guides/interface.md#save-a-list-of-links) — done.
- [One bandwidth limit](guides/large-captures.md#leave-some-of-the-line-free) for all captures of the computer (`bandwidth`) — done.
- [The disk space](guides/interface.md#see-what-takes-the-space) that collections, projects and kinds of data take, as a page and a command (`maruvan storage usage`) — done.
- [The screenshots of two captures side by side](guides/interface.md#see-what-changed), and a chart of how many items the captures of a project have (`maruvan captures timeline`) — done.
- [A viewer of videos](guides/interface.md#watch-videos), with subtitles, chapters and comments, and [the web version of a post](guides/interface.md#read-a-blog) — done.
- [Files dropped on the page](guides/interface.md#import-files): lists of links, web archives and packages of Maruvan — done.

## 0.8 — desktop app

- An app with an installer for Windows, macOS and Linux, settings and strategy rules in the
  interface, notifications.
- A **Docker image**, CI on three systems, messages of the CLI in **Russian**.

## 0.9 — language models

- Optional **LLM features** with the user's own key (BYOK): describing projects, a project
  from a description in words, explaining errors, checking capture quality, summaries of
  changes ([ADR-0012](adr/0012-llm-byok.md)).

## 0.10 — social networks and clouds

- X/Twitter (import and browser recording), VK, Mastodon, Bluesky, gallery-dl.
- Imports of the output of instaloader (profiles of Instagram).
- OneDrive, Dropbox, Cloud Mail.ru, logins through OAuth.

## 1.0

- A stable plugin API and a plugin catalog.
- Server mode with users and roles.
- Signed WACZ and trusted timestamps (RFC 3161).
- An export profile for Ruarxive and sending packages there.
- Semantic search and questions to the archive.

Later, in the order users ask for them: more CMS, data portals, SharePoint, code repositories,
IMAP mail, copies from the Wayback Machine, imports of the output of apibackuper and of wiki dumps
by WikiTeam, a browser extension. A strategy does not depend on the others and may come earlier, also as a plugin.

## How the roadmap changes

The roadmap follows the specification. A new strategy, a change of priorities or a moved
feature is recorded in the specification or an ADR first; this page is updated in the same
change. See [Documentation](development/documentation.md).
