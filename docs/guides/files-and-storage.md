# Files, FTP, S3 and cloud drives

[Русская версия](../ru/guides/files-and-storage.md)

Six strategies save files and folders that a server hands out without a login:

| Source | Strategy | Link |
|---|---|---|
| A file behind a direct link | `file.http` | `https://example.org/report.pdf` |
| A folder or a file on an anonymous FTP server | `storage.ftp` | `ftp://ftp.example.org/pub/` |
| A public bucket of S3, MinIO or Yandex Object Storage | `storage.s3.public` | `https://example-bucket.s3.amazonaws.com/data/` |
| A public share of Nextcloud or ownCloud | `cloud.nextcloud.public` | `https://cloud.example.org/s/AbCdEf123` |
| A public file or folder of Yandex Disk | `cloud.yandex_disk.public` | `https://disk.yandex.ru/d/AbCdEf123` |
| A Google Drive folder, file or document shared by link | `cloud.gdrive.public` | `https://drive.google.com/drive/folders/AbCdEf123` |

Each one records the exchanges with the server in WARC (`data/api/*.warc.gz`) and puts the
files under `data/files/` with the folder structure of the source. Checksums are computed
for every file and checked against what the server reports where it reports one.

## Quick example

```bash
maruvan detect https://example.org/report.pdf
```

```bash
maruvan project new https://example.org/report.pdf -o project.yaml
```

```bash
maruvan run project.yaml
```

The same three commands work for an `ftp://` link, a bucket URL or a share link: detection
recognizes the source and offers its strategy.

## Where file bodies go

`file.http`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public` and `cloud.gdrive.public` (and the wiki strategies for uploaded
files) share two options:

| `payload_policy` | File body |
|---|---|
| `auto` (default) | In `data/files/` and in WARC up to `payload_threshold` (default 100 MB); larger files only in `data/files/`. Since 0.5 a file that an earlier capture of the project has too is [only in `data/files/`](../reference/storage-and-environment.md#files-that-captures-share) as well |
| `both` | In `data/files/` and in WARC |
| `files-only` | Only in `data/files/`; WARC keeps the request and a `metadata` record with the response headers, the size, the sha256 and where the file is stored |
| `warc-only` | Only in WARC |

`both` keeps a complete web archive record of every file; `files-only` halves the disk use
for big files. See [interrupted and large captures](large-captures.md#where-big-files-go).

## A file by URL: `file.http`

Downloads one file, records the exchange in WARC and computes its sha256. The file name
comes from `Content-Disposition` or the URL and is made safe for any file system.

```yaml
maruvan: "1.0"
kind: project
name: example-annual-report
title: Example annual report 2026
description: The PDF of the annual report published on example.org.
target:
  url: https://example.org/files/annual-report-2026.pdf
  type: file
  scope: file
strategy:
  id: file.http
  options:
    expected_sha256: 3f5a9c0e1d2b4a6f8e7c9b0a1d2e3f4a5b6c7d8e9f0a1b2c3d4e5f6a7b8c9d0e
    max_bytes: 2GB
```

- `expected_sha256`: the checksum you expect (64 lowercase hex digits). On a mismatch the
  file is still saved, a warning explains it, and the run ends with exit code 5.
- `max_bytes`: refuse files larger than this. A larger file stops the run with exit code 2
  and nothing is saved.

A download that breaks off is continued, not started again, when the server allows it: it
sent `Accept-Ranges: bytes` and an `ETag` or `Last-Modified` with the file. Maruvan asks for
the rest with `Range` and `If-Range` and accepts it only if the server answers `206` for the
same version of the file; if the file changed, or the server cannot send parts, the
download starts again from byte 0. Retries that bring no new bytes count against the
network retries.

When the retries run out, the run ends with exit code 1, keeps the received part in the
`.partial` capture and says so:

```
the download of https://example.org/files/dump.zip broke off at byte 1073741824 of 2147483648: ...; the received part is kept, run the same command again to continue it
```

Run the same command again to continue from that byte, also after Ctrl+C or `kill -9`.
`--fresh` starts over. See [stop and resume](large-captures.md#stop-and-resume).

A file joined from several responses is always saved in `data/files/`: it is not one HTTP
response, so WARC keeps a `request` and a `metadata` record for each part, with its byte
range and status, and one `metadata` record for the file with its sha256 and the list of
parts. With `payload_policy: warc-only` a warning says the file went to `data/files/`.

Detection treats a link as a file when the server sends it as an attachment or as
something other than HTML. A known file extension only makes detection more confident.

Options: [reference](../reference/strategies.md#filehttp).

## An FTP server: `storage.ftp`

Walks the folders of an anonymous FTP server breadth first from the start folder. Each
listing and each file is a WARC `resource` record with its `ftp://` address; a `metadata`
record next to it keeps the FTP control conversation, as Heritrix does. The password is
never written.

```yaml
maruvan: "1.0"
kind: project
name: example-ftp-pub
title: ftp.example.org /pub
description: The public folder of the old FTP server of Example.
target:
  url: ftp://ftp.example.org/pub/
  type: ftp
  scope: folder
strategy:
  id: storage.ftp
  options:
    encoding: cp1251
    exclude: ["*.iso", "incoming/*"]
    max_total_bytes: 50GB
```

- `encoding` (default `utf-8`): the encoding of file names on the server. Old Russian
  servers often use `cp1251`, `koi8-r` or `cp866`.
- `max_depth` (default 30): folder levels below the start folder; `0` saves only the start
  folder.
- `include` and `exclude`: glob patterns for paths relative to the start folder, such as
  `docs/*.pdf`. An excluded folder is not entered.
- `max_files`, `max_total_bytes`, `max_file_bytes`: limits.
- `retries` (default 3): reconnects after a dropped connection.

An interrupted capture continues where it stopped; a file continues with `REST` where the
server supports it. So does a capture whose server stopped answering (exit code 1) or went
away (exit code 8), also when it is still away the next time: run the same command later.

Only anonymous login is supported. FTP accounts, FTPS and SFTP are not built yet.

Options: [reference](../reference/strategies.md#storageftp).

## A public S3 bucket: `storage.s3.public`

Lists a public bucket page by page without a signature (`ListObjectsV2`, or the V1 form if
the server answers so) and downloads its objects. The keys of one listing page are
downloaded before the next page is asked, so the queue stays small on buckets with millions
of keys. The ETag of a simple upload is the MD5 of the object and is checked.

It works with Amazon S3, Yandex Object Storage, DigitalOcean Spaces and other S3-compatible
servers such as MinIO and Ceph.

```yaml
maruvan: "1.0"
kind: project
name: example-open-data
title: Example open data bucket
description: Public datasets of Example in the bucket example-open-data.
target:
  url: https://example-open-data.s3.amazonaws.com/datasets/
  type: storage.s3
  scope: folder
strategy:
  id: storage.s3.public
  options:
    include: ["*.csv", "*.json"]
    max_total_bytes: 100GB
```

- The prefix in the link (`datasets/` above) limits the capture to keys under it.
- `style`: `virtual` (the bucket in the host name), `path` (the bucket as the first path
  segment) or `auto`: known hosts decide, other servers are tried path style first.
- `include` and `exclude`: glob patterns for keys relative to the prefix.
- `page_size` (default 1000): keys per listing request.
- An object whose answer breaks off is asked for again; one that never comes whole is left
  out and named in `logs/skipped.tsv` (`failed:network`). When five in a row do not come, the
  run stops with exit code 1, and the same command goes on with them.

Website endpoints (`*.s3-website-*`) serve index pages, not listings: use the bucket's
REST endpoint.

Options: [reference](../reference/strategies.md#storages3public).

## A Nextcloud or ownCloud share: `cloud.nextcloud.public`

Walks a public share over WebDAV without an account: `PROPFIND` lists a folder, `GET`
fetches a file. Every exchange, with the `PROPFIND` request body, goes to WARC. Checksums
the server keeps (SHA1, MD5) are checked.

```yaml
maruvan: "1.0"
kind: project
name: example-share
title: Example project files
description: The public Nextcloud share with the files of the Example project.
target:
  url: https://cloud.example.org/s/AbCdEf123
  type: cloud.nextcloud
  scope: folder
strategy:
  id: cloud.nextcloud.public
```

- `endpoint`: `dav` (`/public.php/dav/files/<token>`, Nextcloud 29 and newer), `webdav`
  (`/public.php/webdav`, older Nextcloud and ownCloud) or `auto`: `dav`, then `webdav`.
- `max_depth`, `include`, `exclude` and the limits work as for FTP.
- Files and folders whose answers break off are treated as the objects of an S3 bucket.

Shares protected by a password are not supported yet: detection marks them and the run
stops with an explanation.

Options: [reference](../reference/strategies.md#cloudnextcloudpublic).

## A Yandex Disk file or folder: `cloud.yandex_disk.public`

Saves a public file or folder of Yandex Disk (`https://disk.yandex.ru/d/…`,
`https://disk.360.yandex.ru/d/…`, `yadi.sk/…`) without an account, in three steps:

1. Maruvan lists the resource over the public Yandex Disk API. The API answers go to WARC
   (`data/api/yadisk-api-*.warc.gz`).
2. The external tool **ydiskarc** downloads the files.
3. Maruvan compares the size, MD5 and SHA-256 of every file with the API and moves the files
   to `data/files/` in the folder structure of the resource.

```yaml
maruvan: "1.0"
kind: project
name: example-disk
title: Example public folder
description: The public Yandex Disk folder with the materials of the Example project.
target:
  url: https://disk.yandex.ru/d/AbCdEf123
  type: cloud.yandex_disk
  scope: folder
strategy:
  id: cloud.yandex_disk.public
```

ydiskarc is a separate program (MIT). Install it and check that Maruvan finds it:

```bash
maruvan tools install ydiskarc
```

(or `uv tool install ydiskarc==1.1.0 --with tqdm` on your own: ydiskarc 1.1.0 needs `tqdm` and
does not install it. If a run says `No module named 'tqdm'`, run `maruvan tools install
ydiskarc` again)

```bash
maruvan tools status ydiskarc
```

Without ydiskarc the strategy is marked unavailable and `maruvan run` exits with code 4.

- The whole public resource is saved. For a folder inside a public folder (`/d/KEY/path`),
  use the link of the public folder itself.
- `metadata_only`: save the structure and the metadata (the API answers, the inventory and
  the entities) without files.
- `verify_checksums` (on by default): a file that differs from the API checksums is kept,
  and the run ends with exit code 5.
- `parallel`: parallel downloads, with ydiskarc 1.2 or newer.
- `payload_policy` and `payload_threshold` work as described in
  [where file bodies go](#where-file-bodies-go). ydiskarc downloads the files outside the
  WARC recorder, so WARC gets a `resource` record with the body, or a `metadata` record with
  the digest and the path of the file.

Besides `data/files/`, the capture keeps the raw output of ydiskarc in `data/raw/ydiskarc/`
and the check result of every file in `data/raw/yadisk/inventory.jsonl`. Files ydiskarc did
not save are listed in `data/logs/skipped.tsv`, and the capture is partial (exit code 3).

Options: [reference](../reference/strategies.md#cloudyandex_diskpublic).

## A Google Drive folder, file or document: `cloud.gdrive.public`

Saves a Google Drive folder with its subfolders, a file, or a Google document shared with
anyone who has the link. Nothing asks you to sign in, and access checks are never bypassed.

```yaml
maruvan: "1.0"
kind: project
name: example-drive
title: Example shared folder
description: The Google Drive folder with the public materials of the Example project.
target:
  url: https://drive.google.com/drive/folders/AbCdEf123
  type: cloud.gdrive
  scope: folder
strategy:
  id: cloud.gdrive.public
```

It works in one of two ways, chosen by `mode`:

- **`web`, without a key** (the default when no key is listed). The folder list comes from
  a Drive web page, files from the download links a browser uses. Sizes are not known
  before the run and there are no checksums to check. These pages are not an API, so
  Google may change them.
- **`api_key`, with a Google API key.** Drive API v3 gives complete listings with sizes,
  and Maruvan checks the MD5, SHA-1 and SHA-256 that Drive reports. Create the key in Google
  Cloud, add it with `maruvan auth add api_key` and list `api_key:NAME` in `credentials`;
  see [logins](logins-and-certificates.md#api-keys). The key is masked in WARC.

Google documents are exported: Docs to DOCX and PDF, Sheets to XLSX and PDF, Slides to PPTX
and PDF, Drawings to SVG and PNG. `export_formats` replaces the formats of one kind, and
`odf: true` adds ODT, ODS and ODP. Google Forms and Sites have no file to export.

- `include`, `exclude`, `skip_types`, `accept_types`, `max_depth` and the limits work as
  for FTP; `metadata_only` lists the folders and downloads nothing.
- Google limits the downloads of a popular file for a day. Such a file is tried again at
  the end of the run (`quota_retries`); if it still fails, the capture is partial (exit
  code 3). Run the same command later: saved files are not fetched again.
- The quota of your API key is another one: when it is used up, the run stops with exit code
  7, the class `quota` and the reason Google gives (since 0.2). The capture
  keeps what it has, and the same command goes on from there when the quota is back.
- Items that ask to sign in, files whose owner disabled downloads and items that cannot be
  exported are not saved. `logs/skipped.tsv` lists them with the reason. A start link that
  asks to sign in ends the run with exit code 4.

Options: [reference](../reference/strategies.md#cloudgdrivepublic).

## What you get

```
data/
├── api/<prefix>-*.warc.gz       every exchange: listings, PROPFIND, downloads; the prefix is
│                                file, ftp, s3, nextcloud, yadisk-api or gdrive
├── files/…                      the files in the folder structure of the source
├── logs/skipped.tsv             files that were not saved and why (when there are any)
└── normalized/entities.jsonl.gz folder and file entities with sizes and checksums
```

The [interface](interface.md#look-through-files) shows them as a file manager, the
[HTML view](export.md) as lists.

## Save the source again

Run the same project again and Maruvan makes a new capture, compares it with the earlier ones and
says what changed at the source (since 0.5, all strategies of this page but `file.http`):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

[`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff) lists them, with the size and the
SHA-256 of both versions of a file in `--json`.

A file is *gone* only when the capture read the list of its folder to the end and the file was not
in it. These do not count as deleted:

- files that the project leaves out (`max_file_bytes`, `skip_types`, `exclude`, `max_depth`) or that
  could not be downloaded: the list still has them;
- everything in a folder that could not be read, or whose list was not whole or not understood;
- everything, when a limit stopped the capture before all folders were listed.

A folder list of Google Drive without an API key does not prove that something was deleted when it
is empty or has more than 100 entries: Google does not say whether such a page is whole. List an
[API key](#a-google-drive-folder-file-or-document-cloudgdrivepublic) to be sure. See the
[history of a project](../reference/storage-and-environment.md#history-of-a-project) for the rules.

### Only what changed

Since 0.5 a run can leave out the files that did not change (all strategies of this page but
`file.http`):

```bash
maruvan run NAME --incremental
```

It reads all lists again, compares each file with what an earlier capture has, and downloads only
those that are new or changed. In the interface it is the button **Save only what changed**. The
viewers still show every file, and say which capture has it.

| Source | A file is the same when these are |
|---|---|
| FTP | Size and date. A server without `MLSD` gives the date to the minute, or only the day of old files |
| S3 | ETag and size |
| Nextcloud, ownCloud | Path, ETag (the date without one) and size |
| Yandex Disk | Path, SHA-256 (MD5 without one) and size |
| Google Drive with an [API key](#a-google-drive-folder-file-or-document-cloudgdrivepublic) | Path, checksums and size; for a Google document the time of the last change and the formats of the project |

- A file that was moved or renamed is downloaded again. The exception is a Nextcloud share of one
  file: the server gives no path for it, so a new name alone is not noticed.
- FTP has no checksums: a file that changed but kept its size and date is not noticed. A full
  capture finds it.
- Google Drive without an API key gives no checksums and no exact time, so everything is downloaded again.
- What an earlier capture could not save, or saved damaged, is downloaded again.

The run makes a full capture, and warns why, when there is nothing to go on from: the last capture was
made by another strategy, with another login or from another address, a capture that it needs is
damaged or not here, or the strategy saves everything every time. An interrupted run is continued in the
mode it was started in; `--fresh` starts anew.

An incremental capture needs the captures before it, back to the last full one. `maruvan captures delete`
does not delete those without it. See [incremental captures](../concepts/capture-package.md#incremental-captures).

## Limits

- No logins: only public files, anonymous FTP, unsigned S3 requests, shares without a
  password and Drive items shared with anyone who has the link.
- `file.http` saves one file. For many files behind links on a page, crawl the page with
  `web.site.http` and `accept_types` or `goal: text`; see
  [websites](websites.md#content-first-goal-and-priority).

## Related

- [Interrupted and large captures](large-captures.md)
- [Export](export.md)
- [Strategy catalog, sections 1.7–1.9, 1.11–1.13](../03-strategies.md) (in Russian)
