---
paths:
  - "packages/maruvan-core/src/maruvan_core/history.py"
  - "packages/maruvan-core/src/maruvan_core/checked.py"
  - "packages/maruvan-core/src/maruvan_core/previous.py"
  - "packages/maruvan-core/src/maruvan_core/versions.py"
  - "packages/maruvan-core/src/maruvan_core/compare.py"
  - "packages/maruvan-core/src/maruvan_core/textdiff.py"
  - "packages/maruvan-core/src/maruvan_core/timeline.py"
  - "packages/maruvan-core/src/maruvan_core/screenshots.py"
  - "packages/maruvan-core/src/maruvan_core/catalog/index.py"
  - "packages/maruvan-cli/src/maruvan_cli/serve/differences.py"
  - "packages/maruvan-cli/src/maruvan_cli/serve/histories.py"
  - "tests/history_fixture.py"
  - "tests/test_history*.py"
  - "tests/test_listed_*.py"
  - "tests/test_compare*.py"
  - "tests/test_textdiff.py"
  - "tests/test_timeline.py"
  - "tests/test_screenshots.py"
  - "tests/screenshot_fixture.py"
---

# History and comparison of captures

What a strategy says of its lists, and what it asks the source about known objects, is in the rule
of the strategy.

## The history

`history.py` (ADR-0049): what is new, changed, gone, returned and missing in every capture of a
project, in `<storage>/history/<project_id>.sqlite` (in the user cache for a read-only storage),
found by comparing the captures; a package has only observations. `open_history` brings it up to
date: a capture after the last one is added, any other change builds it again. `revision_of` says
what a version is, `_find_lost` what is gone, `_judge_lost` holds a mass disappearance back until
the next capture. A change of a rule or a table raises its `SCHEMA_VERSION`.

## What a run saw

`checked.py` has the observations beside the entities: the lines of `RunOutput.checked`
(`checked.jsonl.gz`) and the areas of `coverage.checked`.

## Counts of changes, and the tests

`record_changes` of `catalog/index.py` writes the counts into `captures.changes_json`; the runner
calls it after the job is finished, the commands that move captures once for each project
(`_compare` of the CLI).

Tests in `tests/test_history.py` (the rules, with `tests/history_fixture.py`),
`tests/test_history_run.py` and `tests/test_listed_folders.py` (the five folder strategies, with one
tree on every test server of `tests/folders_fixture.py`), and `tests/test_listed_wikis.py`,
`tests/test_listed_wiki_engines.py` and `tests/test_listed_xwiki.py` (the wikis, with
`tests/wikis_fixture.py`), and `tests/test_listed_wordpress.py` (with `tests/blog_fixture.py`), and
`tests/test_listed_telegram.py` (both strategies, with `tests/chats_fixture.py`), and
`tests/test_listed_websites.py` (with `tests/pages_fixture.py`).

## Two captures side by side

`compare.py` is `maruvan captures diff` (FR-DIFF-01…03, AC-27), for the interface too: which objects
differ says `History.between` (the states at two captures, never the entities of two packages;
`_difference` has the rules), their versions are read from the packages. The `revision` of an event
has the attachments in it, `edited` says that it is another version. `textdiff.py` finds the words
that differ, with a limit of work. Tests in `tests/test_compare.py` (random histories against the
source), `tests/test_compare_sources.py` (real runs) and `tests/test_textdiff.py`.

`screenshots.py` (FR-DIFF-05, ADR-0071) gives `compare.py` the pictures of both captures, apart from the objects: a page may look
different with the same text. A page is the address that was asked for (`requested_url`), and the name of a file in an entity is believed
only when it is one that `web.page.browser` writes. `same` compares files, not points. The thumbnails of the viewer come from there too.
Notifications ask `compare_captures` without pictures. Tests in `tests/test_screenshots.py` with `tests/screenshot_fixture.py`.

## A project in time

`timeline.py` (FR-VER-06) is `maruvan captures state` and `maruvan captures history`: a project at
the time of a capture, which knows only what the captures up to it said, and the events of one
object (`tests/test_timeline.py`). Both and `compare.py` read the versions that the history names
through `versions.py`.

`project_timeline` (FR-DIFF-04) is `maruvan captures timeline` and the chart of the interface: the numbers of `project_state` for
every capture, from one query (`History.numbers`). The counts in the catalog (`changes_json`) are not enough for it: they have what
changed, not how many there are.
