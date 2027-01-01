---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/takeout/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/mail/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/webarchive/*.py"
  - "tests/takeout_fixture.py"
  - "tests/mail_fixture.py"
  - "tests/test_import_takeout.py"
  - "tests/test_import_mail.py"
  - "tests/warc_fixture.py"
  - "tests/test_import_warc.py"
  - "tests/test_import_warc_cli.py"
---

# Imports of exports and mail

## The strategies

- `import.google.takeout` in `takeout/` (reads `target.path`, project format 1.1, ADR-0020; tests
  build exports in `tests/takeout_fixture.py`).
- `import.mail` in `mail/` (mbox, EML, EMLX, Maildir, PST through `readpst` found on `PATH`;
  entities are a generator over the SQLite state; tests use `tests/mail_fixture.py` and a fake
  readpst; readpst runs through the tool adapter).

## Web archives of other programs

`import.warc` in `webarchive/` (ADR-0059). Nothing in a foreign file is trusted:

- `sources.py` finds the files and opens a WACZ; a name in it passes `safe_member_path`.
- `records.py` reads them. `scan` finds the pieces of a compressed file with `zlib`, which checks their
  CRC, and gives warcio one piece at a time. Never run `ArchiveIterator` over a whole foreign file: on a damaged one it
  may take the file for one without compression and never end. `per_record` packs a file again that has no
  pieces by record, with the same content.
- `state.py` has the index in `.tmp/warc.sqlite`, one transaction per file. Requests are kept only when they change
  something: a form (its body goes into the key) or an answer that is no page (`Sec-Fetch-Dest`).
- `entities.py` is both the last step of the import and the normalizer, from the files of the package only. It has an
  index of its own, because `isPartOf` of a foreign record says nothing about our captures and an address may have many
  records.
- `draft.py` writes the project of `maruvan import FILE`. It refuses what has no records before a project is made.

A body with `Transfer-Encoding: chunked` is put together by `body_of` of `warcread.py`, which `recorded.py` uses
too: records of Maruvan never have that header.
