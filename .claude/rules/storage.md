---
paths:
  - "packages/maruvan-core/src/maruvan_core/storage.py"
  - "packages/maruvan-core/src/maruvan_core/location.py"
  - "packages/maruvan-core/src/maruvan_core/settings.py"
  - "packages/maruvan-core/src/maruvan_core/relocate.py"
  - "packages/maruvan-core/src/maruvan_core/sharing.py"
  - "packages/maruvan-core/src/maruvan_core/usage.py"
  - "tests/test_storage_location.py"
  - "tests/test_shared_files.py"
  - "tests/test_usage.py"
---

# Storage folder and shared files

## Where the storage is

`location.py` (FR-STO-14): which folder is the storage (`--storage`, `MARUVAN_STORAGE`, `storage:`
of the settings file in `settings.py`, the built-in one) and whether it is there; `StorageWatch` is
for processes that live long. A missing storage raises `StorageUnavailable` (exit 8, not an
`Unavailable` resource), and nothing may be created in its place: the runner looks at the package
folder every `STORAGE_CHECK` seconds. Catalog connections are not kept open between transactions,
because the system kills a process that touches the WAL index of a disk that is gone.

`relocate.py` is `maruvan storage move` (`maruvan-moving.json` in both folders while it copies).
`package.is_companion` knows the `._NAME` files of macOS on ExFAT, `delete_tree` deletes such trees.

Tests in `tests/test_storage_location.py`; `MARUVAN_CONFIG` names a temporary settings file in all
tests.

## Files that an earlier capture has too

`sharing.py` (ADR-0053, FR-STO-07): a file that an earlier capture of the project has too is made a
clone of that one, or a hard link, or stays a copy; there is no folder `blobs/`. `SharedFiles` finds
it by SHA-256 in the manifests, the newest capture first, and compares both files before `share`. A
clone is made as soon as a strategy says `package.register(…, sha256=)`, a hard link only when the
package is being closed, because what is written into it is written into the other capture too.
`choose_policy` of `payload.py` (strategies) leaves such a file out of WARC with
`payload_policy: auto`. The import and `relocate.py` share too. A failure never stops a capture.
`MARUVAN_SHARE_FILES` is `auto`, `clone`, `link` or `off`. Tests in `tests/test_shared_files.py`
(AC-28) ask the disk where a file lies (`place`).

## What it takes on the disk

`usage.py` (ADR-0070, FR-STO-10): `measure` walks through the storage and counts blocks, not the sizes of files. Nothing of it
is written to the disk. A file with shared blocks (`clone_id`, or a hard link) counts for the first that has it, so the order matters: projects
before the trash, whole captures before interrupted ones. A new folder of the storage needs a line in `PARTS`, or it is "other";
a new folder of a package may need one in `kind_of`. Files beside the folders of collections and projects (`.DS_Store`, and `._name` on exFAT)
are no projects. The command is `maruvan storage usage`, the page `Storage.tsx` with `serve/usages.py`. Tests in `tests/test_usage.py`;
clones of Btrfs and XFS were never seen on a real disk.
