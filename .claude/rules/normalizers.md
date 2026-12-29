---
paths:
  - "packages/maruvan-core/src/maruvan_core/normalize.py"
  - "packages/maruvan-core/src/maruvan_core/rebuilt.py"
  - "packages/maruvan-core/src/maruvan_core/recorded.py"
  - "packages/maruvan-core/src/maruvan_core/warcindex.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/saved_files.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/site_documents.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/web_site_normalize.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/**/*normalize.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/*/entities.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/formats.py"
  - "tests/capture_contract.py"
  - "tests/papers_site.py"
  - "tests/test_normalize*.py"
  - "tests/test_recorded.py"
  - "tests/test_site_documents.py"
  - "tests/test_produces.py"
---

# Normalizers and contents in WARC records

## Normalizers

Normalizers (`normalize.py`, `rebuilt.py`, FR-ENT-03, FR-ENT-07, ADR-0036): entry points
`maruvan.normalizers`, classes with `id`, `version`, `handles` and `normalize(CaptureReader)`;
`maruvan normalize` builds entities again from the raw layer and keeps those that differ in
`<storage>/normalized/<capture_id>/`, never in the package. Read entities through
`export.iter_entities`, which finds them. Ids come from `capture.ids.of(kind, native_id)`.

## What the strategies share with them

`wiki.*` (`wiki/entities.py`), `telegram.*` (`telegram/normalize.py`) and `cms.wordpress.api`
(`wordpress/entities.py`) build the entities of a run with their normalizer too, `web.site.http`
shares `parse_page` and `page_entity` with `web_site_normalize.py`, and the documents of a site with
`site_documents.py` (ADR-0047), which decides only by what the WARC record has: a change there
raises the version of the normalizer. Tests in `tests/test_site_documents.py` use
`tests/papers_site.py`.

The file strategies (`file.http`, `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public`) share the functions of their `entities.py` with their `normalize.py`,
which reads the WARC records through `WarcIndex` (`warcindex.py`: the last record of a URL counts,
damage is an error) and finds the copy in `files/` with `SavedFiles` (`saved_files.py`); it looks
for answers and never repeats the crawl.

`cloud.gdrive.public` does the same with its `inventory.jsonl` and WARC.

`web.page.browser`, `import.mail` and `import.google.takeout` write what only the capture knows into
`data/raw/browser|mail|takeout/*.jsonl`; for captures of 0.1, without these files, their normalizers
make the same lines from `CaptureReader.package_entities()`. The two imports fill their SQLite state
again and share `iter_entities` of their `storage.py`.

## The contract of all captures

`tests/capture_contract.py` rebuilds every finished capture of the tests (also without the files of
`NEW_FILES`) and wants the same entities. A built-in strategy without a normalizer fails
`tests/test_normalize.py`.

## Contents that are only in WARC

`recorded.py` (ADR-0047) is the only reader of a content that may be only in a WARC record: an
entity `file` with `file: null`, a `raw_ref` to the record and the SHA-256 of its body in
`content_hash`. `place_of` says where it is, `Contents` gives a temporary copy and checks it;
`places` of the index has the place in every capture. `tests/capture_contract.py` reads every such
file of the tests. Tests in `tests/test_recorded.py`.
