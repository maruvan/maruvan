# The capture package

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
- `stats` (requests, bytes, entities) and `coverage` (what was saved completely and why a
  capture stopped early);
- the environment: OS, whether a proxy was used, User-Agent, `robots.txt` policy (`n/a`
  for strategies where it does not apply), TLS verification, masked headers, host
  overrides and client certificate bindings when used;
- `artifacts`: every payload file with its path, role, size, sha256 and MIME type.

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
| `web/` | Web capture in WACZ layout (see below) | `web.site.http`, `web.page.browser`, `telegram.channel.preview` |
| `api/` | WARC files with the exchanges of API and protocol strategies | `file.http`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `wiki.*` |
| `files/` | Downloaded or imported files in the source folder structure | `file.http`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `cms.wordpress.api` (media), `wiki.*` (uploads), `import.google.takeout` (by service), `web.page.browser` (PDF and DOM snapshot) |
| `screenshots/` | Full-page PNG and a WebP thumbnail of each page | `web.page.browser` |
| `media/<message id>/` | Photos, videos, voice messages and stickers | `telegram.channel.preview` |
| `raw/telegram_preview/` | Channel info and messages as JSON | `telegram.channel.preview` |
| `wiki/` | `site.json`, `pages.jsonl`, `revisions.jsonl.gz`, `files.jsonl`; MediaWiki also `dump.xml.gz` and `logs.jsonl.gz` | `wiki.*` |
| `mail/<folder>/` | One EML file per message, in the mail folder structure | `import.mail` |
| `source/` | mbox and PST files kept whole | `import.mail` (with `keep_source`) |
| `raw/<tool>/` | Native output of an external tool | strategies that run external tools |
| `raw/yadisk/`, `raw/gdrive/` | `inventory.jsonl`: every listed file with the result of its checksum check | `cloud.yandex_disk.public`, `cloud.gdrive.public` |
| `logs/` | Strategy logs, such as `skipped.tsv`, and `<tool>.log` of each external tool run | `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.yandex_disk.public`, `cloud.gdrive.public`, `import.mail`, `import.google.takeout`, strategies that run external tools |
| `normalized/` | `entities.jsonl.gz`: normalized entities | all strategies that produce entities |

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
entity was built from. Entities can always be rebuilt from the source layer.

`maruvan export CAPTURE --format jsonl` writes them as a plain `.jsonl` file.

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
  same payload was already saved in this capture.
- **Large files**: strategies with the `payload_policy` option can keep a large body only in
  `files/` and write a WARC `metadata` record that points to it. The default (`auto`) keeps
  both up to 100 MB and only the file above that.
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
3. At the end the run writes the entities, removes `.tmp/` and `maruvan-resume.json`,
   computes checksums, writes the tag files and renames the folder from `.partial` to its
   final name in one atomic step.

A folder without `.partial` is always a finished package. If a run of a resumable strategy
is interrupted or blocked by the source (exit code 7), the `.partial` folder stays and the
next run continues it. Other strategies discard an interrupted capture. A `.partial` folder that cannot be resumed (another
strategy or other options), or a run with `--fresh`, makes Maruvan rename the folder to
`.abandoned` and start a new capture. Details:
[interrupted and large captures](../guides/large-captures.md).

## Complete and partial captures

A capture is `partial` when the strategy stopped before saving everything, for example
because a limit such as `max_pages` or `max_duration` was reached. A partial capture is
still finalized as a valid package. `bag-info.txt` says `Maruvan-Status: partial`,
`maruvan.json` explains the reason in `coverage`, and `maruvan run` exits with code 3
(`partial`). See [exit codes](../reference/machine-interface.md#exit-codes).

## Verifying a package

`maruvan verify` recomputes the sha256 of every file and compares it with the manifests. It
also checks `Payload-Oxum` and reports files under `data/` that no manifest lists:

```bash
maruvan verify example-org
```

A project name checks all of its finished captures, `--all` every capture in the storage,
and a path any bag. Exit code 5 means a file is missing, changed or not listed; see
[Command line](../reference/cli.md#maruvan-verify).

Any other BagIt tool can check a capture too. With [bagit-python](https://github.com/LibraryOfCongress/bagit-python):

```bash
bagit.py --validate path/to/capture
```

Manifest paths follow RFC 8493: `%`, CR and LF in a file name are written as `%25`, `%0D`
and `%0A`. bagit-python 1.8 does not decode `%25`, so it reports a file whose name holds a
`%` as missing; `maruvan verify` reads both forms.

An exported WACZ file can be checked with [py-wacz](https://github.com/webrecorder/py-wacz):

```bash
wacz validate -f capture.wacz
```

Both tools are in the development dependencies of this repository, so `uv run bagit.py`
and `uv run wacz` work in a checkout.

Background, in Russian: [technical specification, section 9](../02-technical-specification.md).
