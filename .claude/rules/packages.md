---
paths:
  - "packages/maruvan-core/src/maruvan_core/package.py"
  - "packages/maruvan-core/src/maruvan_core/package_import.py"
  - "packages/maruvan-core/src/maruvan_core/web.py"
  - "packages/maruvan-core/src/maruvan_core/warc.py"
  - "tests/test_package_*.py"
  - "tests/test_safe_names.py"
  - "tests/test_web_index.py"
  - "tests/test_masked_addresses.py"
  - "tests/test_mask_headers.py"
---

# Capture packages

## Web captures

Web captures go to `data/web/` in WACZ layout (`web.py`: SURT, CDXJ, pages, datapackage).

## Names

Names in a package (FR-STO-05, FR-STO-12): a path gets `safe_filename` (`file_http.py`), a title
`shown_name`, which is also the rule of the paths up to 0.4, so normalizers look for both (`older`
of `SavedFiles.body`). `PackageWriter` refuses what `fits_manifest` of `package.py` does not take,
except in a partial capture without `names_checked` in its `maruvan-resume.json`, which an earlier
version began; `settle_names` renames what an external tool wrote. Tests in
`tests/test_safe_names.py`.

## Line ends on Windows

`write_text` writes `\r\n` there, which the formats allow. A text whose checksum is kept somewhere is
written with `write_bytes` (`project.yaml`, `datapackage.json` for the player), or the checksum is
taken from the file. A text that was read as bytes has the line ends of the computer that made the
package: `Storage.register` makes them `\n` before it compares.

## Files that a run registered

What `PackageWriter.register` says about a file is kept in `.tmp/registered.jsonl` for a resumed
capture.

## Read-only packages

Finished and imported packages are read-only (`package.make_read_only`, files only): a test that
damages one makes the file writable first.

## Import

Import (`package_import.py`, FR-IMP-06): `maruvan import` copies a package (BagIt ZIP or capture
folder) into `<storage>/.import-…`, treats everything in it as untrusted, verifies it and moves it
into the project with the same id, or one made from its `project.yaml`.
