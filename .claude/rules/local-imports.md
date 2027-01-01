---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/takeout/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/mail/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/webarchive/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/telegram_desktop/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/tool_output/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/mirror/*.py"
  - "tests/mirror_fixture.py"
  - "tests/test_import_mirror*.py"
  - "tests/tool_output_fixture.py"
  - "tests/test_import_tool_output*.py"
  - "tests/takeout_fixture.py"
  - "tests/mail_fixture.py"
  - "tests/test_import_takeout.py"
  - "tests/test_import_mail.py"
  - "tests/warc_fixture.py"
  - "tests/test_import_warc.py"
  - "tests/test_import_warc_cli.py"
  - "tests/telegram_desktop_fixture.py"
  - "tests/test_import_telegram_desktop.py"
  - "tests/test_import_telegram_desktop_cli.py"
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
  pieces by record, with the same content. `Unxz` gives the content of a `.warc.xz` as a stream with a limit of memory (ADR-0065):
  the index cannot name a record in such a file, so it is always packed again. A damaged one is kept in `raw/warc/` too.
- `state.py` has the index in `.tmp/warc.sqlite`, one transaction per file. Requests are kept only when they change
  something: a form (its body goes into the key) or an answer that is no page (`Sec-Fetch-Dest`).
- `entities.py` is both the last step of the import and the normalizer, from the files of the package only. It has an
  index of its own, because `isPartOf` of a foreign record says nothing about our captures and an address may have many
  records.
- `draft.py` writes the project of `maruvan import FILE`. It refuses what has no records before a project is made.

A body with `Transfer-Encoding: chunked` is put together by `body_of` of `warcread.py`, which `recorded.py` uses
too: records of Maruvan never have that header.

## Exports of Telegram Desktop

`import.telegram_desktop` in `telegram_desktop/` (ADR-0060). One capture has one chat, and nothing else of an account goes
into the package, its logs or its messages: contacts, sessions and IP addresses stay out.

- `sources.py` opens the export, a folder or a ZIP file (`PackedExport`, ADR-0065). `Messages` needs any place of
  `result.json`, so that one file is unpacked into a temporary folder; the others are read from the ZIP. Names without the mark
  of UTF-8 are tried in several encodings.
- `export.py` reads `result.json` as a stream, because it may have gigabytes. `chats_in` finds the chats by the literal
  `"messages": [` and the head before it, so it does not parse what is not a chat. `Messages` gives one message at a time with
  its offset, goes on after a damaged place and names it. Never `json.load` the file.
- `messages.py` maps one message. The format has no version: fields were added and renamed since 2018, so
  each reader takes the old and the new form. In the place of a file that was not exported is an English sentence, which
  `unsaved_kind` knows. A new sentence of Telegram Desktop goes there.
- `entities.py` is both the last step of the import and the normalizer. The entities are those of `telegram.channel.mtproto`, with
  the same `native_id` when `target.url` gives the username, so the history compares both. `gone` is never told: an export
  may have only a period.
- `importer.py` copies the files of the messages. A path in the file is foreign: it passes `safe_member_path`, and a link out of the
  folder is not followed. `ChooseChat` has the list of chats for the CLI.
- `draft.py` writes the projects of `maruvan import`, with `portable_path` of `maruvan_core/drafts.py`.

Exports before Telegram Desktop 4.0 (June 2022) have only local times without a zone. `Clock` turns them into UTC with the option `timezone`, or
with the zone of this computer.

## Mirrors of HTTrack and wget

`import.mirror` in `mirror/` (ADR-0065). A capture of files, never a WARC made from them: the site did not send what is in the files.

- `sources.py` knows a mirror. In `maruvan import` a mirror of HTTrack comes right after the outputs of tools, because a site may have any
  other file; a mirror of wget comes last, because only the names of its folders tell it.
- `httrack.py` reads what HTTrack wrote. The headers of `hts-cache/new.zip` are in the extra field of the **local** header of an
  entry, and `zipfile` shows only that of the central directory. `X-Save` may have the folders of another computer before the name.
- `addresses.py` makes an address from a path. It is a guess, and `address_from` says so.
- `survey.py` lists the files and their addresses once, for the run, the estimate and the draft of the project.
- `TOOL_FILES` and the cache have cookies and the command line with a password of a proxy: never copy them, except `new.zip`.
- What HTTrack could not save is a warning and no `partial`: the import lost nothing. `gone` is never told.

The format of the cache is from the source code of HTTrack, which is under the GPL: use it for facts, never copy code. No real mirror of
HTTrack was at hand, so the fixture is made from the description.

## Output of wparc and ydiskarc

`import.wparc` and `import.ydiskarc` in `tool_output/` (ADR-0061). The raw layer and the entities are those of `cms.wordpress.api` and
`cloud.yandex_disk.public`, made by the code of these strategies: a test for each compares a capture from the network with the
import of the same source. So a change of their entities or raw files changes the imports too.

- `sources.py` knows an output by what is in it. `output_at` comes first in `maruvan import`, because an output of wparc may have
  a WARC file and one of ydiskarc any ZIP. `Tree` finds files only by listing folders, so no name from a list leads out of the
  output, and no link is followed.
- `copies.py` copies the files and knows them again after a stop.
- `wparc.py`: wparc of 2022 saved error pages under the names of media (`is_error_page`). A dump with a login has drafts and emails:
  `private_records` in the coverage, which `maruvan export` warns about.
- `ydiskarc.py`: the inventory is the source of the normalizer, `_metadata.json` only adds what the API said of an item. `.ydiskarc`
  has the API key of the user: never copy it.
- `gone` is never told: an output may be older than the captures that the project has.
