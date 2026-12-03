# Files, FTP, S3 buckets, Nextcloud shares

Strategies for single files and file storages. Each keeps the source structure, records the
exchanges in WARC where the protocol allows, and checks checksums the server provides. Check
which are installed in `maruvan describe --json` and read their `options_schema`.

| Resource | Detected type | Strategy |
|---|---|---|
| A file by a direct link | `file` | `file.http` |
| An anonymous FTP server or folder (`ftp://...`) | `ftp` | `storage.ftp` |
| A public bucket of S3, MinIO or Yandex Object Storage | `storage.s3` | `storage.s3.public` |
| A public share of Nextcloud or ownCloud (`/s/TOKEN`) | `cloud.nextcloud` | `cloud.nextcloud.public` |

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
propose a prefix, filters or caps before asking for confirmation. The S3 dry run counts only
the keys that pass the filters, and reads only the first listing pages of a large bucket:
when the plan says the listing is not complete, its counts are a lower bound.

All of them are resumable: an interrupted run continues with the same command.

## Access

- Only anonymous FTP, unsigned S3 listing and public shares are supported. A bucket that
  denies listing, an FTP server that needs a login, or a password-protected share ends with
  exit code 4. Tell the user what is closed. Do not ask for keys or share passwords to put
  into the project, and never put a password into an `ftp://user:pass@...` URL: the CLI
  rejects it as a secret.
- Cloud drives that `describe` does not list (Yandex.Disk, Google Drive, Dropbox and others)
  may be detected but have no installed strategy in this version. Say so; do not try to
  save them with a web crawl unless the user asks for a copy of the web page itself.
