# Guides

[Русская версия](../ru/guides/README.md)

Task-oriented pages: one per kind of source, plus pages for logins, long captures, export
and automation. Each guide says which strategy to choose, shows a project file, the options
that matter and what ends up in the capture package.

New to Maruvan? Start with the [quickstart](../getting-started/quickstart.md).

## Pick a guide

| I want to save… | Guide | Strategy |
|---|---|---|
| A whole website, a section of it or a few pages without JavaScript | [Websites and web pages](websites.md) | `web.site.http` |
| A website that JavaScript builds | [Websites and web pages](websites.md#crawl-a-website-in-a-browser-websitebrowser) | `web.site.browser` |
| A large JavaScript website, with Docker or Podman | [Websites and web pages](websites.md#crawl-a-large-site-with-browsertrix-crawler-websitebrowsertrix) | `web.site.browsertrix` |
| A page that needs JavaScript, scrolling or a login | [Websites and web pages](websites.md) | `web.page.browser` |
| The posts, pages, comments and media of a WordPress site as data | [Websites and web pages](websites.md#a-wordpress-site-as-data-cmswordpressapi) | `cms.wordpress.api` |
| A WordPress site as data and as it looks | [Websites and web pages](websites.md#data-and-a-web-copy-cmswordpresshybrid) | `cms.wordpress.hybrid` |
| An RSS or Atom feed, a podcast with its episodes | [RSS and Atom feeds, podcasts](feeds.md) | `feed.rss` |
| A video, all videos of a channel, a playlist: YouTube, VK Video, RuTube | [Videos, channels and playlists](video.md) | `video.ytdlp` |
| A public Telegram channel | [Telegram](telegram.md) | `telegram.channel.preview` |
| A Telegram channel, group or chat through your account, with comments | [Telegram](telegram.md#with-your-account-telegramchannelmtproto) | `telegram.channel.mtproto` |
| A MediaWiki, DokuWiki, Confluence, XWiki or Wiki.js wiki | [Wikis](wikis.md) | `wiki.mediawiki.api`, `wiki.dokuwiki.api`, `wiki.confluence.api`, `wiki.xwiki.api`, `wiki.wikijs.graphql` |
| A file behind a direct link | [Files, FTP, S3 and cloud drives](files-and-storage.md) | `file.http` |
| A folder on an anonymous FTP server | [Files, FTP, S3 and cloud drives](files-and-storage.md) | `storage.ftp` |
| A public S3, MinIO or Yandex Object Storage bucket | [Files, FTP, S3 and cloud drives](files-and-storage.md) | `storage.s3.public` |
| A public Nextcloud or ownCloud share | [Files, FTP, S3 and cloud drives](files-and-storage.md) | `cloud.nextcloud.public` |
| A public Yandex Disk file or folder | [Files, FTP, S3 and cloud drives](files-and-storage.md) | `cloud.yandex_disk.public` |
| A Google Drive folder, file or document shared by link | [Files, FTP, S3 and cloud drives](files-and-storage.md) | `cloud.gdrive.public` |
| A WARC or WACZ file of another program | [Local imports](local-imports.md#web-archives-importwarc) | `import.warc` |
| A website that HTTrack or wget saved as files | [Local imports](local-imports.md#mirrors-of-httrack-and-wget-importmirror) | `import.mirror` |
| A chat or an account that Telegram Desktop exported | [Local imports](local-imports.md#telegram-importtelegram_desktop) | `import.telegram_desktop` |
| What wparc or ydiskarc saved without Maruvan | [Local imports](local-imports.md#output-of-wparc-and-ydiskarc-importwparc-importydiskarc) | `import.wparc`, `import.ydiskarc` |
| A Google Takeout export | [Local imports](local-imports.md) | `import.google.takeout` |
| Mailboxes: mbox, EML, EMLX, Maildir, PST | [Local imports](local-imports.md) | `import.mail` |

Pages for every kind of source:

- [The interface in the browser](interface.md) — `maruvan serve`: save a link, follow the
  capture and open it without commands.
- [Logins and client certificates](logins-and-certificates.md) — browser profiles with a
  login, TLS client certificates, WordPress application passwords, API keys, how secrets stay out
  of archives.
- [Interrupted and large captures](large-captures.md) — resume, limits, the crawl queue,
  where big files go.
- [View and export](export.md) — `maruvan view`, WACZ, BagIt ZIP, JSON Lines, CSV, a static HTML view.
- [Automation and AI agents](automation-and-agents.md) — cron, CI, JSON output, exit codes,
  agents.
- [Connect Maruvan to AI agents](ai-agents.md) — the skill, the MCP server and the plugin
  in Claude Code, Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI and
  other agents.

The full list of strategies and their options is in the
[strategy reference](../reference/strategies.md).

## How Maruvan picks a strategy

Maruvan first finds out what is behind a link, then offers the strategies that can save
it. You can let it choose or choose yourself.

### 1. See what is behind the link

```bash
maruvan detect https://example.org/
```

`maruvan detect` makes a few light requests and prints the resource candidates: the type
(`website`, `website.mediawiki`, `telegram.channel`, `storage.s3`…), the scope (`site`,
`page`, `channel`, `folder`…), a confidence, and the strategies that apply, with one marked
`recommended`. It accepts several links at once, bare domains and `@telegram_names`.
Add `--json` for the machine-readable result. See [`maruvan detect`](../reference/cli.md#maruvan-detect).

Some candidates have no strategy: a single Telegram post is detected as a post and as its
channel, and only the channel can be saved. See the [roadmap](../roadmap.md) for what is
coming.

### 2. Draft a project file

```bash
maruvan project new https://example.org/ --policy recommended -o project.yaml
```

`maruvan project new` runs detection, picks a strategy and writes a draft `project.yaml`.
Without `-o` it prints the YAML to stdout. Check the `title` and `description` it drafts
before the first run.

When only one strategy applies, it is chosen. When several apply, as for every website, the
command asks in a terminal; in a script it stops with exit code 2 and lists them. Choose in one of
two ways:

```bash
maruvan project new https://wiki.example.org/ --strategy wiki.mediawiki.api -o project.yaml
```

```bash
maruvan project new https://wiki.example.org/ --policy recommended -o project.yaml
```

Other useful flags:

- `--scope SCOPE` picks a candidate by scope when several candidates have strategies, for
  example `--scope page` for one page of a site. Since 0.6, `--scope section` saves
  [one section of a site](websites.md#one-section-of-a-site).
- `--set KEY=VALUE` sets a strategy option; repeat it for several options. Values are read
  as YAML: `--set max_pages=500`, `--set history=false`.
- `--name`, `--title`, `--description`, `--collection` fill the project fields.

See [`maruvan project new`](../reference/cli.md#maruvan-project-new).

### 3. Run it

```bash
maruvan run project.yaml
```

A project file without `strategy.id` is also accepted: `maruvan run` detects the resource
at start and writes the chosen strategy into the stored copy of the project. Pass
`--policy recommended` when several strategies may apply.

Local imports (Google Takeout, mail) are not detected: their project files name the
strategy explicitly. For a web archive, a Telegram export and the output of wparc or ydiskarc, `maruvan import PATH` writes the project itself. See [local imports](local-imports.md).

## Related

- [How Maruvan works](../concepts/how-it-works.md)
- [Project file reference](../reference/project-file.md)
- [Strategy catalog](../03-strategies.md) (design document, in Russian)
