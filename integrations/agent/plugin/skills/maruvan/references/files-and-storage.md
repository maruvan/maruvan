# Files, FTP, S3 buckets, Nextcloud shares, Yandex.Disk, Google Drive

Strategies for single files and file storages. Each keeps the source structure, records the
exchanges in WARC where the protocol allows, and checks checksums the server provides. Check
which are installed in `maruvan describe --json` and read their `options_schema`.

| Resource | Detected type | Strategy |
|---|---|---|
| A file by a direct link | `file` | `file.http` |
| An anonymous FTP server or folder (`ftp://...`) | `ftp` | `storage.ftp` |
| A public bucket of S3, MinIO or Yandex Object Storage | `storage.s3` | `storage.s3.public` |
| A public share of Nextcloud or ownCloud (`/s/TOKEN`) | `cloud.nextcloud` | `cloud.nextcloud.public` |
| A public file or folder of Yandex.Disk (`disk.yandex.ru/d/KEY`, `disk.360.yandex.ru/d/KEY`, `yadi.sk/...`) | `cloud.yandex_disk` | `cloud.yandex_disk.public` |
| A Google Drive folder, file or Google document shared with anyone who has the link | `cloud.gdrive` | `cloud.gdrive.public` |

Usually exactly one strategy applies. Say which one and go on with the workflow.

## File by URL

`file.http` downloads one file and checks its sha256. The detection estimate has the size
when the server reports it. If the user gives a known checksum, put it into the matching
option so the run verifies it. A page that only links to a file is a web page, not a file:
ask which file the user means.

## Storages

FTP, S3 and Nextcloud strategies walk the whole tree. Their options filter by path patterns
(`include`, `exclude`), by type, and cap the size of one file, the number of files and the
total bytes. A public bucket can hold terabytes: if the estimate is large or unknown,
write a prefix, filters or caps into the project and name them in the plan. The S3 dry run counts only
the keys that pass the filters, and reads only the first listing pages of a large bucket:
when the plan says the listing is not complete, its counts are a lower bound.

All of them are resumable: an interrupted run continues with the same command.

## Yandex.Disk

`cloud.yandex_disk.public` lists the public resource over the Yandex.Disk API, then downloads
the files with the external tool ydiskarc and checks their size, MD5 and SHA-256 against the
API. It saves the whole public resource: for a link to a folder inside a public folder
(`/d/KEY/path`) ask for the link of the public folder itself. The detection estimate gives the
number of top-level items or the size of a file; the dry run adds the top-level file count and
bytes and warns when the top folder holds more items than ydiskarc saves. With `metadata_only` only the
structure and the metadata are saved, without files.

ydiskarc is a separate program. Check it before the run:

```bash
maruvan tools status ydiskarc --json
```

If it is missing, the strategy is marked unavailable in `describe` and `maruvan run` exits with
code 4. Give the user the install command from the status output and wait; do not install
tools yourself unless the user asks for exactly that. Then `maruvan tools install ydiskarc`
prints the plan (version, folder, size) and exits with code 2; add `--yes` only after the
user agrees to it. Exit code 3 means some files were not
downloaded: `logs/skipped.tsv` in the capture lists them. Exit code 5 means a file differs
from the checksums of the API: the file is kept, report it.

## Google Drive

`cloud.gdrive.public` saves a folder with its subfolders, a file, or a Google document.
Documents are exported: Docs to DOCX and PDF, Sheets to XLSX and PDF, Slides to PPTX and PDF,
Drawings to SVG and PNG. `export_formats` replaces the formats of one kind, `odf: true` adds
ODT, ODS and ODP. Google Forms and Sites have no file to export: they are listed as skipped.

- Without a key (the default) the folder list comes from a Drive web page: no sizes in the
  estimate and no checksums. Say so when you report the result.
- With a Google API key the listing is complete, sizes are known before the run and Drive
  checksums are checked. The user creates the key in Google Cloud and adds it themselves, once,
  with `maruvan auth add api_key` for the address of the Drive API (see `credentials.md`); the
  project lists `api_key:NAME` in `credentials`. Never write the key into the project,
  `--set`, a URL or an environment variable yourself.
- Exit code 3 with "download quota": Google limits downloads of popular files for a day.
  Tell the user to run the same command later; saved files are not fetched again. Exit code
  7 with `error_class` `quota`: the quota of the API key is used up. The capture is kept; the
  same command goes on when the quota is back, within a day.
- Items that ask to sign in, and files whose owner disabled downloads, are not saved:
  `logs/skipped.tsv` in the capture lists them with the reason. A start link that asks to
  sign in ends with exit code 4.

## Outcome of FTP, S3 and Nextcloud runs

- Exit code 3: some files could not be downloaded (denied, missing, network). The listing and
  the other files are kept; `coverage.skipped` counts the `failed:*` reasons and
  `logs/skipped.tsv` in the capture lists the files. "no file was saved" means only the
  listing was kept, as with a bucket that lists its keys but denies every object: say so.
- Exit code 8: the server does not answer (DNS, refused connection, TLS certificate), or the
  start file or folder itself could not be saved. Nothing was kept; report the message. For an
  untrusted certificate the message names the project option to set.

## Update a saved folder

`maruvan run NAME --incremental` reads the lists again and downloads only files that are new or changed.
FTP tells it by size and date, so a file changed under the same size and date is found only by a full
capture. Google Drive needs an API key for it; without one everything is downloaded again.
`unchanged` in the `stats` of the manifest counts what did not change; the other counts are of this
capture only.
Do not report the unchanged files as missing.

## Access

- Only anonymous FTP, unsigned S3 listing and public shares are supported. A bucket that
  denies listing, an FTP server that needs a login, or a password-protected share ends with
  exit code 4. Tell the user what is closed. Do not ask for keys or share passwords to put
  into the project, and never put a password into an `ftp://user:pass@...` URL: the CLI
  rejects it as a secret.
- Cloud drives that `describe` does not list (Dropbox, OneDrive and others)
  may be detected but have no installed strategy in this version. Say so; do not try to
  save them with a web crawl unless the user asks for a copy of the web page itself.
