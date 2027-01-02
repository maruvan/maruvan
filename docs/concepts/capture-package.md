# The capture package

[Русская версия](../ru/concepts/capture-package.md)

Every run of a project writes one *capture*. A capture is a folder in the
[BagIt 1.0](https://www.rfc-editor.org/rfc/rfc8493) format: payload files under `data/`,
checksums for all of them and a few tag files that describe the capture. The package is
meant to be understood and verified without Maruvan.

This page describes what is inside. How to get a capture out of the storage as a file:
[export](../guides/export.md).

## Layout

```
20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4/
├── bagit.txt                BagIt version and tag file encoding
├── bag-info.txt             capture id, title, project id, status, payload size
├── manifest-sha256.txt      sha256 of every payload file
├── tagmanifest-sha256.txt   sha256 of the tag files
├── maruvan.json             provenance manifest
├── project.yaml             the project file used for this run
├── README.txt               a short description for people
└── data/                    payload: what was saved
```

The folder name is the start time in UTC and the capture id. Capture ids, project ids and
entity ids are ULIDs with a type prefix: `cap_…`, `prj_…`, `ent_…`.

## Tag files

**`bag-info.txt`** holds:

- `Bagging-Date`, `Bag-Software-Agent` (`Maruvan/<version>`) and `Payload-Oxum` (bytes and
  number of payload files);
- `External-Identifier` — the capture id;
- `External-Description` — the project title;
- `Maruvan-Project-ID` — the permanent project id;
- `Maruvan-Status` — `complete` or `partial`;
- `Source-Organization` — the project `operator`, when the project sets one.

**`maruvan.json`** is the provenance manifest. It follows the
[`manifest` schema](../../schemas/src/maruvan_schemas/json/manifest-1.0.schema.json) and
records:

- the project: id, name, title, collection, the sha256 of the project copy, the input URL
  or path, the canonical URL, resource type and scope;
- the strategy: id, version and the options as they were applied;
- software: Maruvan, Python, the strategy package and libraries, the browser and the
  external tools that ran, with their versions;
- `started_at`, `finished_at` and `status`;
- `mode` (since 0.5): `full`, or `incremental` when what did not change since
  `parent_capture_id` is not in the capture (see [incremental captures](#incremental-captures));
- `stats` (requests, bytes, entities) and `coverage` (what was saved completely, why a
  capture stopped early and, since 0.5, [what was checked](#what-a-capture-checked));
- the environment: OS, whether a proxy was used, User-Agent, `robots.txt` policy (`n/a`
  for strategies where it does not apply), TLS verification, masked headers, host
  overrides and client certificate bindings when used;
- `artifacts`: every payload file with its path, role, size, sha256 and MIME type, and
  the schema of its format where the MIME type does not tell it (see
  [schemas of the data](#schemas-of-the-data)).

URLs in the manifest pass through secret masking (see
[safety and ethics](safety-and-ethics.md#secrets)).

**`project.yaml`** is a copy of the stored project file at the start of the run. Secrets in
URLs (secret query parameters, a password in `user:password@`) are replaced with
`<masked>`. References to environment variables such as `${MARUVAN_PROXY}` stay as they
are, so the copy tells where a value came from without revealing it.

**`README.txt`** says in plain text what the capture is, where it came from, when and with
which strategy it was made, and where to look inside.

## Payload folders

Which folders appear depends on the strategy. All of them are under `data/`.

| Folder | Contents | Written by |
|---|---|---|
| `web/` | Web capture in WACZ layout (see below) | `web.site.http`, `web.site.browser`, `web.site.browsertrix`, `web.page.browser`, `telegram.channel.preview`, `import.warc` |
| `api/` | WARC files with the exchanges of API and protocol strategies | `file.http`, `feed.rss`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `wiki.*` |
| `files/` | Downloaded or imported files in the source folder structure | `file.http`, `feed.rss`, `video.ytdlp`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `cms.wordpress.*` (media), `wiki.*` (uploads), `import.google.takeout` (by service), `web.page.browser` (PDF and DOM snapshot) |
| `screenshots/` | Full-page PNG and a WebP thumbnail of each page | `web.page.browser` |
| `media/<message id>/` | Photos, videos, voice messages and stickers | `telegram.channel.preview` |
| `raw/telegram_preview/` | Channel info and messages as JSON | `telegram.channel.preview` |
| `wiki/` | `site.json`, `pages.jsonl`, `revisions.jsonl.gz`, `files.jsonl`; MediaWiki also `dump.xml.gz` and `logs.jsonl.gz` | `wiki.*` |
| `mail/<folder>/` | One EML file per message, in the mail folder structure | `import.mail` |
| `source/` | mbox and PST files kept whole | `import.mail` (with `keep_source`) |
| `raw/<tool>/` | Native output of an external tool | strategies that run external tools |
| `raw/yadisk/`, `raw/gdrive/` | `inventory.jsonl`: every listed file with the result of its checksum check | `cloud.yandex_disk.public`, `import.ydiskarc`, `cloud.gdrive.public` |
| `raw/feed/` | `page-0001.xml`, …: the pages of the feed as they came; `pages.jsonl` and `media.jsonl`: one line per page and per attached file (since 0.7) | `feed.rss` |
| `raw/yt-dlp/` | `videos.jsonl` and `lists.jsonl`: one line per video and per list; `videos/` and `lists/`: what yt-dlp says of them, without cookies and short-lived addresses (since 0.7) | `video.ytdlp` |
| `raw/browser/` | `pages.jsonl`: what the browser showed, page by page: title, language and text of the screen | `web.page.browser`, `web.site.browser` |
| `raw/browsertrix-crawler/` | `pages.jsonl`, `extraPages.jsonl`, `skippedPages.jsonl`: the pages that Browsertrix Crawler opened and the addresses that it left out; `settings.yaml`: what it was told (since 0.7) | `web.site.browsertrix` |
| `raw/warc/` | `files.jsonl`: where each WARC file came from, and its checksum there; the other files of a WACZ (since 0.7) | `import.warc` |
| `raw/mirror/` | `files.jsonl`: each file of the mirror with its address; `mirror.json`: the folder and what made it; `new.zip`: the cache of HTTrack (since 0.7) | `import.mirror` |
| `raw/telegram_desktop/` | `result.json`: the chat as Telegram Desktop exported it; `files.jsonl`: the files that its messages name; `import.json`: the source and its checksum (since 0.7) | `import.telegram_desktop` |
| `raw/takeout/` | `files.jsonl`: the archive and the original path of every imported file | `import.google.takeout` |
| `raw/mail/` | `folders.jsonl` and `messages.jsonl`: where each folder and message was in the source | `import.mail` |
| `logs/` | `maruvan.jsonl`, the job log: the events of the runs, secrets masked; strategy logs, such as `skipped.tsv`, and `<tool>.log` of each external tool run | every capture (`maruvan.jsonl`); `feed.rss`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `import.mail`, `import.google.takeout`, `import.warc`, strategies that run external tools |
| `normalized/` | `entities.jsonl.gz`: normalized entities; `checked.jsonl.gz` (since 0.5): [what the capture checked and did not save](#what-a-capture-checked) | all strategies that produce entities; `checked.jsonl.gz`: strategies that report it |

What each strategy saves, in detail: [guides](../guides/README.md).

### The web part: WACZ layout

`data/web/` is laid out as [WACZ 1.1.1](https://specs.webrecorder.net/wacz/1.1.1/), so it can
be zipped and replayed without repacking:

```
data/web/
├── archive/*.warc.gz        WARC files
├── indexes/index.cdxj       CDXJ index of the WARC records
├── pages/pages.jsonl        list of pages
├── logs/                    crawl.log.tsv and skipped.tsv
├── datapackage.json         WACZ package descriptor with sha256 of every file
└── datapackage-digest.json  digest of datapackage.json
```

`maruvan export CAPTURE --format wacz` zips this folder into a `.wacz` file.

### Normalized entities

`data/normalized/entities.jsonl.gz` holds one JSON object per line, gzip-compressed. Each
entity follows the [`entity` schema](../../schemas/src/maruvan_schemas/json/entity-1.0.schema.json):
`id`, `kind` (`file`, `page`, `message`, …), `url`, `title`, dates, author, file
information with sha256, and `raw_ref` — the artifact and record in the source layer the
entity was built from.

The file says what the version of Maruvan that made the capture read out of the source. A
later version can build the entities again with
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) (since 0.2); they
are kept in the storage, outside the package, under the same ids.

`maruvan export CAPTURE --format jsonl` writes them as a plain `.jsonl` file.

`kind` and the common fields are the same for every strategy. Fields that only one platform
has, such as the subscribers of a Telegram channel or the `From` header of a message, are in
`extra`; their schema depends on the strategy (see below).

### What a capture checked

Since 0.5 (manifest version 1.2) a capture can say what it checked at the source besides what
it saved. Without that, "not checked" cannot be told from "deleted". The strategies that list
folders report it (`storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public` and `cloud.gdrive.public`), those for wikis (`wiki.*`),
`cms.wordpress.*`, those for Telegram (`telegram.*`), `web.site.http` and `feed.rss`. There are two parts:

- `data/normalized/checked.jsonl.gz` has a line for every object that the source named or
  answered about and that the capture did not save: `kind`, `native_id`, `state` (`same`: it did
  not change since the earlier `capture` that has its content, `present`: it is there but was not
  saved, `gone`: the source says it does not exist, or said so to the earlier `capture` with the time `since`,
  in a project that [does not keep all captures](../reference/project-file.md#keep)), `reason` and, where the `native_id` does not tell it, the `parent` of the object: its
  folder, or the page of an attachment; see the
  [`checked` schema](../../schemas/src/maruvan_schemas/json/checked-1.0.schema.json);
- `coverage.checked` in `maruvan.json` has the areas that were looked through as a whole: a
  list that was read to its end (`by: listing`, apart from the branches in `except`), or a range
  of numbers (`by: range`). `only` says what the project chose, such as the namespaces of a wiki.
  `by: part` is an area that was not looked through as a whole: nothing is deleted because of it. An
  empty list means that no area was looked through as a whole, for example because a limit stopped the
  capture before all folders were listed. `cms.wordpress.*` always give an empty list, because the
  lists of WordPress leave out records without a word: it asks the site about each missing record
  instead, and the answers are lines of `checked.jsonl.gz`. Without the field the capture could not ask
  about all of them. `telegram.*` asks about each missing message in the same way: the list is empty when
  all have an answer, else it has an area `by: part`. `web.site.http` asks about each known page that no
  link led to; its list is empty when every one is saved or has a line, else the field is missing.
  The list of `feed.rss` is always empty: a feed drops old entries, so an entry that is not in it is not gone.

```json
"checked": [
  {"kinds": ["file", "folder"], "of": "public/", "by": "listing", "except": ["public/data/2023/"]},
  {"kinds": ["message"], "of": "examplechannel", "by": "range", "from": 4611, "to": 4711},
  {"kinds": ["page"], "by": "listing", "only": {"namespaces": ["0", "14"]}}
]
```

These are observations. The package does not say that an object is new, changed or deleted:
Maruvan finds it by comparing the captures of a project and keeps it in the
[history of the project](../reference/storage-and-environment.md#history-of-a-project).

### Incremental captures

Since 0.5 a capture can leave out what did not change (`maruvan run --incremental`, FR-VER-02). It is a
package of its own with its own checksums, and it has:

- `mode: incremental` and `parent_capture_id`, the capture before it, in `maruvan.json`; the parent
  may be incremental too, and the captures back to the nearest full one are its *chain*;
- the files and entities that are new or changed, and the answers of the source of this run;
- a line `same` in `checked.jsonl.gz` for everything that did not change, with `capture`, the id of the
  capture that has the content, and the `title`, `url`, `size` and dates;
- `unchanged` in `stats` of the manifest: how many there are, by kind.

```json
{"kind": "file", "native_id": "ftp://ftp.example.org/pub/a.txt", "state": "same", "capture": "cap_01JDX0A1B2C3D4E5F6G7H8J9KM", "title": "a.txt", "size": 5}
```

A website has an answer of the site for every address, also for one that did not change. Its WARC record
is a *revisit*: it has the headers of the answer and names the earlier record, whose content it does not
repeat. The profile is `server-not-modified` when the site answered 304, and `identical-payload-digest`
when it sent the same content again. The line of `web/indexes/index.cdxj` says where the content is, so
pictures and styles, which have no line `same`, are found too:

```json
{"url": "https://example.org/logo.png", "mime": "warc/revisit", "status": "304", "earlier": {"capture_id": "cap_01JDX0A1B2C3D4E5F6G7H8J9KM", "records": [{"timestamp": "20261201090000", "url": "https://example.org/logo.png", "mime": "image/png", "status": "200", "digest": "sha1:…", "length": "4120", "offset": "81920", "filename": "….warc.gz"}]}}
```

`records` are lines of the index of that capture. There are two when the record of the address only repeats
another one there; the second has the content.

A page of a wiki is saved with all its versions or not at all, so `wiki/pages.jsonl` and
`wiki/revisions.jsonl.gz` have only the pages that changed. A new attachment of a page that did not change
names the page all the same: its line in `wiki/files.jsonl` has `page_capture`, the capture with the page,
and `parent_id` of its entity is the id that the page would have in this capture. When a wiki sent a file
again and it was the same, the WARC record has the headers and `payload-stored-in`, the capture with the
content.

A WordPress site gives its lists as a whole every time, and `raw/wparc/` has them as they came, also the
records that did not change. The entities and the media files of those are left out. A new post may name a
picture that did not change by the id that the picture would have in this capture, and the address of the
picture in `content_html` is the path that it has in the capture with it. The line `same` of a file has
`author`, the number and the name, when the author is called otherwise than in the capture with the file.

Maruvan reads the chain together: the viewers show everything that the source had, and say which files
an earlier capture has. When a capture of the chain is not here, its files are listed without their
content, and the rest works. No package is changed for this: when the capture comes back, its files are
there again.

A full capture never needs another one. Export the whole chain, not only its last capture, when you give
an incremental capture to somebody: `maruvan export` names the others. The HTML view and the WACZ need no
chain: they take what is missing from it.

## Schemas of the data

A capture names the schemas of its data, so a viewer or a script can read it without
guessing from folder names. Since manifest version 1.1 (`maruvan_manifest_version: "1.1"`)
an artifact in `maruvan.json` may have two more fields:

- `schema` — the format of the file when the MIME type does not tell it:
  - `urn:maruvan:schema:NAME:VERSION` — a JSON Schema in the
    [`maruvan-schemas`](../../schemas/README.md) package;
  - `urn:maruvan:format:NAME:VERSION` — a format described in the table below;
- `extra_schema` — for `normalized/entities.jsonl.gz`: the JSON Schema of `extra` of its
  entities, with one definition per entity kind in `$defs`.

```json
{
  "path": "data/normalized/entities.jsonl.gz",
  "role": "normalized",
  "mime": "application/gzip",
  "schema": "urn:maruvan:schema:entity:1.0",
  "extra_schema": "urn:maruvan:schema:extra:telegram.channel.preview:1.0"
}
```

The schemas of `extra` are in `maruvan-schemas` as `extra/<strategy id>-1.0.schema.json`.
To check `extra` of an entity, validate it against `#/$defs/<kind>` of that schema. In
Python, `maruvan_schemas.by_id(schema_id)` loads a schema by its id. Files whose format is
standard (WARC, CDXJ, the files of the WACZ layout, EML, mbox, downloaded files) have no
`schema`: their role and MIME type tell it.

Formats of raw files:

| Format | Files under `data/` | Strategy | Contents |
|---|---|---|---|
| `urn:maruvan:format:telegram-preview-channel:1.0` | `raw/telegram_preview/channel.json` | `telegram.channel.preview` | The channel as its preview page shows it |
| `urn:maruvan:format:telegram-preview-messages:1.0` | `raw/telegram_preview/messages.jsonl` | `telegram.channel.preview` | One line per message parsed from the preview pages |
| `urn:maruvan:format:telegram-mtproto-channel:1.0` | `raw/telegram/channel.json` | `telegram.channel.mtproto` | The chat as Telegram gives it: title, about, counters, saved photo |
| `urn:maruvan:format:telegram-mtproto-messages:1.0` | `raw/telegram/messages.jsonl` | `telegram.channel.mtproto` | One line per message with its media and saved files |
| `urn:maruvan:format:telegram-mtproto-comments:1.0` | `raw/telegram/comments.jsonl` | `telegram.channel.mtproto` | One line per comment: `post_id` and the fields of a message |
| `urn:maruvan:format:telegram-mtproto-accounts:1.0` | `raw/telegram/accounts.jsonl` | `telegram.channel.mtproto` | One line per user, bot or chat that wrote messages |
| `urn:maruvan:format:telegram-desktop-chat:1.0` | `raw/telegram_desktop/result.json` | `import.telegram_desktop` | The chat as Telegram Desktop exported it, byte for byte |
| `urn:maruvan:format:telegram-desktop-files:1.0` | `raw/telegram_desktop/files.jsonl` | `import.telegram_desktop` | One line per file that a message names: where it is, or why it is not there |
| `urn:maruvan:format:telegram-desktop-import:1.0` | `raw/telegram_desktop/import.json` | `import.telegram_desktop` | The file of the export, its checksum (and that of the ZIP file it was in, `archive`), the chat and the time zone of its times |
| `urn:maruvan:format:wiki-site:1.0` | `wiki/site.json` | `wiki.*` | The wiki: name, version, language, limits |
| `urn:maruvan:format:wiki-pages:1.0` | `wiki/pages.jsonl` | `wiki.*` | One line per page: its fields of the wiki and status |
| `urn:maruvan:format:wiki-revisions:1.0` | `wiki/revisions.jsonl.gz` | `wiki.*` | One line per saved revision with its source |
| `urn:maruvan:format:wiki-files:1.0` | `wiki/files.jsonl` | `wiki.*` | One line per file or attachment: listing, status, saved path |
| `urn:maruvan:format:mediawiki-logs:1.0` | `wiki/logs.jsonl.gz` | `wiki.mediawiki.api` | Log events of the wiki as the API gives them |
| `urn:maruvan:format:mediawiki-export-xml:1.0` | `wiki/dump.xml.gz` | `wiki.mediawiki.api` | Pages in the XML of `Special:Export`; the root element names its version |
| `urn:maruvan:format:gdrive-inventory:1.0` | `raw/gdrive/inventory.jsonl` | `cloud.gdrive.public` | One line per listed item with the result of its download and checksum check |
| `urn:maruvan:format:yandex-disk-inventory:1.0` | `raw/yadisk/inventory.jsonl` | `cloud.yandex_disk.public`, `import.ydiskarc` | The same for Yandex Disk |
| `urn:maruvan:format:ydiskarc-metadata:1.0` | `raw/ydiskarc/_metadata.json`, `raw/ydiskarc/*/_metadata.json` | `cloud.yandex_disk.public`, `import.ydiskarc` | `_metadata.json` of ydiskarc: the API answer for a folder |
| `urn:maruvan:format:browser-pages:1.0` | `raw/browser/pages.jsonl` | `web.page.browser`, `web.site.browser` | One line per page: requested and final URL, status, title, language, text of the screen, saved files, its WARC record |
| `urn:maruvan:format:browsertrix-pages:1.0` | `raw/browsertrix-crawler/*ages.jsonl` | `web.site.browsertrix` | One line per page as Browsertrix Crawler lists it, or per address that it left out |
| `urn:maruvan:format:feed-pages:1.0` | `raw/feed/pages.jsonl` | `feed.rss` | One line per page of the feed: its address, its file, what is wrong with it |
| `urn:maruvan:format:feed-media:1.0` | `raw/feed/media.jsonl` | `feed.rss` | One line per file that the feed names: what it says of it and what became of it |
| `urn:maruvan:format:yt-dlp-videos:1.0` | `raw/yt-dlp/videos.jsonl` | `video.ytdlp` | One line per video: its files, or why it is not there |
| `urn:maruvan:format:yt-dlp-lists:1.0` | `raw/yt-dlp/lists.jsonl` | `video.ytdlp` | One line per channel or playlist: its videos in their order |
| `urn:maruvan:format:yt-dlp-info:1.0` | `raw/yt-dlp/*.info.json` | `video.ytdlp` | What yt-dlp says of a video or a list, without cookies and short-lived addresses |
| `urn:maruvan:format:warc-files:1.0` | `raw/warc/files.jsonl` | `import.warc` | One line per WARC file: the file it came from (`source`, `member` in a WACZ), its size and checksum there, and how many records of each type it has |
| `urn:maruvan:format:mirror-files:1.0` | `raw/mirror/files.jsonl` | `import.mirror` | One line per file of the mirror: its path there (`source`), its address and what the address comes from |
| `urn:maruvan:format:mirror-import:1.0` | `raw/mirror/mirror.json` | `import.mirror` | The folder of the mirror, what made it, and what was left out |
| `urn:maruvan:format:httrack-cache:1.0` | `raw/mirror/new.zip` | `import.mirror` | `hts-cache/new.zip` of HTTrack: the pages as the site sent them, with their headers |
| `urn:maruvan:format:takeout-files:1.0` | `raw/takeout/files.jsonl` | `import.google.takeout` | One line per file: its archive (`part`), its path in the export and its copy in the package |
| `urn:maruvan:format:mail-folders:1.0` | `raw/mail/folders.jsonl` | `import.mail` | One line per mail folder: its path in the mail, its title and its folder in the package |
| `urn:maruvan:format:mail-messages:1.0` | `raw/mail/messages.jsonl` | `import.mail` | One line per message: where it was in the source, its EML file, the flags of Maildir and the `From` line of mbox |
| `urn:maruvan:format:wparc-dump:1.0` | `raw/wparc/*` | `cms.wordpress.api`, `cms.wordpress.hybrid`, `import.wparc` | Native output of `wparc dump`: JSONL per REST API route; the wparc version is in `software` |

A change of the structure of a format or a schema gets a new version in its id; a reader
that does not know a version should fall back to showing the file as it is.

### Choosing how to show a capture

A viewer can choose its presentation from `maruvan.json` alone, without reading the
entities:

1. `project.resource_type` gives the family: `telegram.*` a message feed, `cloud.*`,
   `storage.*` and `ftp` a file tree, `website.wordpress` posts and pages, `website.<wiki>`
   wiki pages, `website` and `web.page` web replay from `data/web/`.
2. `stats.entities` (entity counts by kind) refines it or replaces an unknown resource type:
   `message` with `channel` is a feed, `file` with `folder` a file tree.
3. Without either, a generic list of entities by `kind` works for any capture, as the
   [static HTML view](../guides/export.md#static-html-view) does.

`strategy.id` and `strategy.version` matter only for the details of one strategy: the
`extra_schema` of its entities and the formats of its raw files. Two strategies of one
resource type, such as `telegram.channel.preview` and `telegram.channel.mtproto`, are shown
by the same viewer. `maruvan describe --json` lists the same information for each installed
strategy in `produces` (see [machine interface](../reference/machine-interface.md)).

## WARC files

HTTP exchanges are recorded in [WARC 1.1](https://iipc.github.io/warc-specifications/specifications/warc-format/warc-1.1/)
files, compressed with gzip per record.

- **File names** follow the IIPC recommendation `prefix-timestamp-serial-suffix.warc.gz`,
  for example `maruvan-20261203073108-00000-cap_01m8xd0vm8eya7fjsx008wz8q4.warc.gz`.
  The capture id takes the place of the host name, so the file name does not tell who made
  the archive.
- **Rotation**: a new file starts after 1 GiB.
- **`warcinfo`** opens every file: software, format, the capture id (`isPartOf`), the
  project title, `operator` when set, `robots.txt` policy, User-Agent, strategy and its
  options as JSON (`maruvan-strategy-options`, URL secrets masked), extra request headers
  and host overrides, the list of masked headers and URL parameters.
- **Requests** are sent with `Accept-Encoding: identity`, so sizes and digests describe the
  file itself. `Transfer-Encoding` headers are removed and payloads are stored de-chunked.
- **Deduplication**: `web.site.http` writes a `revisit` record instead of the body when the
  same payload was already saved in this capture. Files that an earlier capture has too
  [share their space on the disk](../reference/storage-and-environment.md#files-that-captures-share)
  with it (since 0.5); each package still has all its files.
- **Large files**: strategies with the `payload_policy` option can keep a large body only in
  `files/` and write a WARC `metadata` record that points to it. The default (`auto`) keeps
  both up to 100 MB and only the file above that, and since 0.5 also for a file that an earlier
  capture of the project has too.
- **After an interruption** WARC files are never appended to. A resumed capture first cuts
  an incomplete last record left by a killed process (`repair_warc`), then continues in a
  new file with the next serial number.

When a WARC file is closed, Maruvan emits a `log` event with `data.warc_segment`: the path,
size and sha256 of the file. A script can use it to copy finished segments elsewhere; see
[events](../reference/machine-interface.md#events).

## How a capture is written

1. The run creates `<capture folder>.partial` with `maruvan-resume.json` (strategy, options,
   start time) and a working folder `.tmp/`.
2. The strategy writes payload into `data/` and keeps its state, such as a crawl queue,
   under `.tmp/`.
3. At the end the run writes the entities, notes in `maruvan-resume.json` that everything is
   saved, computes checksums, writes the tag files and renames the folder from `.partial` to
   its final name in one atomic step.
4. Then it removes `.tmp/` and `maruvan-resume.json`. If the run is killed right before that,
   the next run of the project removes them; the package is complete with them too.

The checksums of a large capture take minutes. A run that is killed meanwhile loses nothing:
the same command computes them again and does not ask the source for anything, also for a
strategy that cannot resume.

A folder without `.partial` is always a finished package. If a run of a resumable strategy
is interrupted or blocked by the source (exit code 7), the `.partial` folder stays and the
next run continues it. Other strategies discard an interrupted capture. A `.partial` folder that cannot be resumed (another
address, another strategy or other options, apart from the ones the strategy declares adjustable), or a run
with `--fresh`, makes Maruvan rename the folder to `.abandoned` and start a new capture. When only the
`credentials` are others, the run stops and the folder stays. Details:
[interrupted and large captures](../guides/large-captures.md).

## Complete and partial captures

A capture is `partial` when the strategy stopped before saving everything, for example
because a limit such as `max_pages` or `max_duration` was reached. A partial capture is
still finalized as a valid package. `bag-info.txt` says `Maruvan-Status: partial`,
`maruvan.json` explains the reason in `coverage`, and `maruvan run` exits with code 3
(`partial`). See [exit codes](../reference/machine-interface.md#exit-codes).

## A finished package does not change

Maruvan never writes to a finished capture. Since 0.2 it also takes
the write permission off the files of a package when a capture is finished or imported, so an
editor or a script does not change them by accident. The folders stay writable, because a
package has to move to the trash and with a renamed project. This is a guard against accidents
and no protection from someone who wants to change a file: the checksums tell that. File
systems without the attribute (exFAT, some network shares) leave the files as they are, and so
do captures made by earlier versions.

To delete a capture, use [`maruvan captures delete`](../reference/cli.md#maruvan-captures-delete).
To write something down about a capture, a project or an entity, use
[`maruvan annotations add`](../reference/cli.md#maruvan-annotations-add): annotations are kept
in the catalog of the storage and exported to a file of their own.

## Verifying a package

`maruvan verify` recomputes the sha256 of every file and compares it with the manifests. It
also checks `Payload-Oxum` and reports files under `data/` that no manifest lists:

```bash
maruvan verify example-org
```

A project name checks all of its finished captures, `--all` every capture in the storage,
and a path any bag. Exit code 5 means a file is missing, changed, unreadable or not listed;
see [Command line](../reference/cli.md#maruvan-verify). Maruvan can also
[check every capture once a month](../guides/automation-and-agents.md#check-captures-every-month).

Any other BagIt tool can check a capture too. With [bagit-python](https://github.com/LibraryOfCongress/bagit-python):

```bash
bagit.py --validate path/to/capture
```

Manifest paths follow RFC 8493: `%`, CR and LF in a file name are written as `%25`, `%0D`
and `%0A`. bagit-python 1.8 does not decode `%25`, so it reports a file whose name holds a
`%` as missing; `maruvan verify` reads both forms.

BagIt tools also differ in what they take for the end of a line, and some cut off white space
there. So no file of a package has a name with a Unicode line separator (U+0085, U+2028,
U+2029) or with a space of any kind at its end: a separator is `_` in the package, and the
spaces are left out. The `title` of the entity keeps them. Captures made by Maruvan 0.4 and
earlier may have such names; `maruvan verify` reads them, and bagit-python reports these files
as missing.

An exported WACZ file can be checked with [py-wacz](https://github.com/webrecorder/py-wacz):

```bash
wacz validate -f capture.wacz
```

Both tools are in the development dependencies of this repository, so `uv run bagit.py`
and `uv run wacz` work in a checkout.

Background, in Russian: [technical specification, section 9](../02-technical-specification.md).
