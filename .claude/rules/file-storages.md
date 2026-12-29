---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/ftp/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/s3/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/nextcloud/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/yandex_disk/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/gdrive/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/file_http.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/file_http_normalize.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/listed.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/unchanged.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/payload.py"
  - "tests/ftp_server.py"
  - "tests/s3_server.py"
  - "tests/nextcloud_server.py"
  - "tests/yandex_disk_server.py"
  - "tests/gdrive_server.py"
  - "tests/folders_fixture.py"
  - "tests/test_storage_ftp.py"
  - "tests/test_storage_s3.py"
  - "tests/test_cloud_*.py"
  - "tests/test_*file_http*.py"
  - "tests/test_listed_folders.py"
  - "tests/test_incremental.py"
---

# Files, file storages and clouds

How a download is written to the disk is in the rule `runs.md`.

## The strategies

- `storage.ftp` in `ftp/` (anonymous FTP on `ftplib`; tests use `tests/ftp_server.py`).
- `storage.s3.public` in `s3/` (public bucket listing without a signature; tests use
  `tests/s3_server.py`).
- `cloud.nextcloud.public` in `nextcloud/` (public shares over WebDAV; tests use
  `tests/nextcloud_server.py`).
- `cloud.yandex_disk.public` in `yandex_disk/` (public API listing in WARC, files by ydiskarc
  through the tool adapter, checked against API MD5/SHA-256; tests use the fake API and fake
  ydiskarc of `tests/yandex_disk_server.py`).
- `cloud.gdrive.public` in `gdrive/` (web endpoints of Google without a key, or Drive API v3 with an
  `api_key:NAME` credential; tests use `tests/gdrive_server.py`).

## Failures of the connection

A strategy with a protocol of its own makes `ConnectionLost` and `Unreachable` itself (the rule
`network.md`).

`storage.ftp` makes the same two errors with `connect_failure`, for every connection that fails for
good; `fault` of `tests/ftp_server.py` makes a server mute or hang up at a command.

## What the lists prove

What a run saw beside the entities, as lines and areas (`checked.py`, the rule `history.md`).

`storage.*` and `cloud.*` report them (`listed.py` of the strategies): a line for everything that a
list named and that has no entity, and the listed area without the branches whose list is not known
to be whole; an answer that may not be a whole list goes into `except`.

## Files that did not change

The five folder strategies compare the *mark* of a file (`listed_mark` and `saved_mark` of their
`entities.py`) through `unchanged.py`; no mark, no line.
