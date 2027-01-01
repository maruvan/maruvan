# maruvan-strategies

Built-in strategies of Maruvan. Each strategy is registered through the
`maruvan.strategies` entry point group and uses the same plugin API as third-party
plugins (FR-STR-14).

| Strategy | Status |
|---|---|
| `file.http` | File by URL: redirects recorded in WARC, payload policy, checksums. Resume is not implemented yet |
| `web.site.http` | Website crawl without JavaScript: scopes page/prefix/host/domain, sitemaps, robots policy (ADR-0006) and Crawl-delay, per-host rate limits, trap guards, ignore sets from grab-site (`global` and `nosortedindex` on by default, 13 more on demand, plus sets from plugins and project files), detection of duplicate pages, URLs from JavaScript, crawl hooks (`maruvan.crawl_hooks`), `#!` URLs of old AJAX sites, a pause while memory is short, seed redirects that extend the scope, requisites of requisites up to `requisites_depth`, lazy-load attributes, document encodings (WHATWG query encoding), optional external pages at depth 1, type filters and stream cut-off, session id removal, deferred retries, crawl logs in `logs/` of the WACZ, seeds files with `{1..N}` ranges, revisit records, dead-host detection, WACZ layout in `data/web/`. Resumable: the crawl state lives in SQLite and survives `kill -9` |
| `web.page.browser` | Pages recorded in a browser (ADR-0017): an installed Chrome or Edge through Playwright (the `browser` extra), every response written to WARC as received, ranges and large bodies fetched again whole over HTTP, POST bodies and their CDXJ keys, autoscroll, lazy images, `<details>`, "show more" selectors, media, full-page screenshot with a WebP thumbnail, optional PDF and DOM snapshot, robots policy for navigation, bot checks reported and not bypassed, WACZ layout in `data/web/`. Browser profiles with a login through the `profile` option (ADR-0018) |

Wiki strategies share the framework in `src/maruvan_strategies/wiki/` (ADR-0019): pages,
revisions with their source text and files through the API of the engine, every API
exchange in `data/api/api-*.warc.gz`, results in `data/wiki/` (`site.json`, `pages.jsonl`,
`revisions.jsonl.gz`, `files.jsonl`) and files in `data/files/`. Limits `max_pages`,
`max_bytes`, `max_duration`; requests go one at a time; resumable through `.tmp/wiki.sqlite`.

| Strategy | Status |
|---|---|
| `wiki.mediawiki.api` | MediaWiki 1.16+ (Fandom, Miraheze, wiki.gg) through the Action API: all namespaces, full history or current revisions, `maxlag`, uploaded files with sha1 checks, optional log, XML dump in the export-0.11 format for `importDump.php` |
| `wiki.dokuwiki.api` | DokuWiki through the reader actions: page tree from `do=index`, old revisions from `do=revisions`, sources from `do=export_raw`, media from the media manager and page sources |
| `wiki.confluence.api` | Public spaces of Confluence Server, Data Center and Cloud through REST v1: pages and blog posts in the storage format with versions, comments, labels and attachments |
| `wiki.xwiki.api` | XWiki through REST: all pages including nested spaces, versions, attachments, objects of pages (blog posts keep their text there) |
| `wiki.wikijs.graphql` | Wiki.js 2.x through GraphQL: the page list, comments and assets; the source from `/s/` and the history when guests have `read:source` and `read:history`, else the rendered HTML |

`storage.ftp` (`src/maruvan_strategies/ftp/`) saves a folder tree or a file of an anonymous
FTP server: `MLSD` or `LIST` (Unix and DOS forms), listings and files as WARC `resource`
records with `ftp://` URIs plus `metadata` records with the control conversation, files in
`data/files/` in the server's folder structure, name encodings such as cp1251, `REST` after a
dropped connection, filters and limits, symlinks not followed, loops cut by the MLSD
`unique` fact. Resumable through `.tmp/ftp.sqlite`. FTPS, accounts and SFTP are not
implemented yet.

`storage.s3.public` (`src/maruvan_strategies/s3/`) saves a public bucket of S3-compatible
storage (Amazon S3, Yandex Object Storage, MinIO, Ceph) or a prefix of it: path style or
virtual-hosted addressing, `ListObjectsV2` without a signature page by page (V1 servers
continue with `marker`), every listing page and object as an HTTP exchange in
`data/api/s3-*.warc.gz`, objects in `data/files/` by key, MD5 checked against simple
ETags, folder markers and Glacier objects skipped, filters and limits. Resumable through
`.tmp/s3.sqlite`. Signed requests and object versions are not implemented.

`cloud.nextcloud.public` (`src/maruvan_strategies/nextcloud/`) saves a public share of
Nextcloud or ownCloud 10 over WebDAV without an account: `/public.php/dav/files/<token>/`
(Nextcloud 29+) or the legacy `/public.php/webdav/` with the token as the Basic user (masked
in WARC), `PROPFIND` exchanges with their request bodies in `data/api/nextcloud-*.warc.gz`,
files in `data/files/` in the share's folder structure, SHA1 and MD5 of `oc:checksums`
checked, links to a folder inside the share and to a single file, "hide download" shares
reported and not bypassed, filters and limits. Resumable through `.tmp/nextcloud.sqlite`.
Shares with a password are not implemented.

`cloud.yandex_disk.public` (`src/maruvan_strategies/yandex_disk/`) saves a public file or
folder of Yandex Disk: the public API listing without authorization in
`data/api/yadisk-api-*.warc.gz`, files downloaded by the external tool ydiskarc into
`data/raw/ydiskarc/`, then size, MD5 and SHA-256 checked against the API and the files moved
to `data/files/`; the inventory in `data/raw/yadisk/inventory.jsonl`. Resumable.

`cms.wordpress.api` (`src/maruvan_strategies/wordpress/`) saves a WordPress site through its
REST API with the external tool wparc: native JSONL in `data/raw/wparc/`, media files in
`data/files/`, entities with sanitized HTML. A WordPress application password
(`app_password:NAME`) reaches wparc through a temporary netrc file. Resumable.

`cms.wordpress.hybrid` (`src/maruvan_strategies/wordpress/hybrid.py`) saves the same data and then
a web copy of every post and page in `data/web/`, by the addresses of the API. The crawl of listed
pages is in `src/maruvan_strategies/web_copy.py`, for any strategy that knows its pages. Resumable.

`cloud.gdrive.public` (`src/maruvan_strategies/gdrive/`) saves a Google Drive folder, file or
document shared by link: the web endpoints of Drive without a key, or Drive API v3 with an
`api_key:NAME` credential (complete listings, checked MD5, SHA-1 and SHA-256, the key masked
in WARC). Exchanges in `data/api/gdrive-*.warc.gz`, files in `data/files/`, Google documents
exported to DOCX/XLSX/PPTX and PDF (ODF on request), download quota errors retried at the end.
Resumable through `.tmp/gdrive.sqlite`.

`import.google.takeout` (`src/maruvan_strategies/takeout/`) imports an export of a Google
account from `target.path` (project format 1.1, ADR-0020): one archive, the parts of a
multi-part export, a folder of parts or an unpacked folder, ZIP or TGZ. Files are copied to
`data/files/` by service with sha256, the source archives are described with size and sha256,
Google Photos JSON (both the old and the 2024 `supplemental-metadata` names) goes into the
media entities, paths that would leave the export are skipped, free space is checked first.
Resumable through `.tmp/takeout.sqlite`. Mail, YouTube, Blogger and the other services are
kept as files.

`import.mail` (`src/maruvan_strategies/mail/`) imports mail from `target.path`: an mbox (also
gzip), EML, Apple Mail EMLX or PST file, or a folder with them (Maildir and Maildir++,
Thunderbird `.sbd` folders). Files are recognized by content. Each message is saved as it was
to `data/mail/<folder>/<number>.eml` with sha256, mbox and PST files are kept whole in
`data/source/`, and every message becomes a `message` entity with sender, recipients, date,
text, sanitized HTML, Gmail labels, Maildir flags, attachments and reply and thread links by
`In-Reply-To` and `References`. PST goes through `readpst` of libpst (GPL-2.0, a separate
process found on `PATH`, never downloaded). mbox is read as a stream and resumes from the
offset of the next message through `.tmp/mail.sqlite`; entities are yielded from the state,
not held in memory.

`telegram.channel.preview` (`src/maruvan_strategies/telegram/`) saves a public Telegram
channel without an account from the web preview `t.me/s/<name>`: pages back to the start,
a period or `max_messages`; messages with text, sanitized HTML, views, edits, forwards,
replies, link previews and polls; photos, videos, voice and stickers in `data/media/` and
WARC; the feed pages with styles, scripts, fonts and images as a web copy in `data/web/`.
Media the preview does not give (large videos, documents) are marked and the capture is
partial. HTML is read with the small DOM of `htmltree.py`. Resumable through
`.tmp/telegram.sqlite`.

Detectors (`maruvan.detectors` entry points): `file`, `wordpress`, `wiki` (MediaWiki, DokuWiki,
Confluence, XWiki, Wiki.js), `ftp`, `s3`, `nextcloud`, `telegram`, `yandex_disk`,
`google_drive` and the generic `web`. Detectors also recognize resources whose strategies are
not implemented yet (Telegram user accounts), so `maruvan detect` already reports them.

`src/maruvan_strategies/ignore_sets/` holds ignore sets copied from
[grab-site](https://github.com/ArchiveTeam/grab-site) under the MIT license; the license
text is in `LICENSE-grab-site` there.
