---
paths:
  - "packages/maruvan-core/src/maruvan_core/runner.py"
  - "packages/maruvan-core/src/maruvan_core/context.py"
  - "packages/maruvan-core/src/maruvan_core/joblog.py"
  - "packages/maruvan-core/src/maruvan_core/events.py"
  - "packages/maruvan-core/src/maruvan_core/limits.py"
  - "packages/maruvan-core/src/maruvan_core/dropped.py"
  - "packages/maruvan-core/src/maruvan_core/diskspace.py"
  - "packages/maruvan-core/src/maruvan_core/writing.py"
  - "packages/maruvan-core/src/maruvan_core/batch.py"
  - "tests/test_run_*.py"
  - "tests/test_resume*.py"
  - "tests/test_adjustable_options.py"
  - "tests/test_crawl_kill.py"
  - "tests/test_disk_space.py"
  - "tests/test_write_failure*.py"
  - "tests/test_job_log.py"
  - "tests/test_limits.py"
  - "tests/test_progress_keeper.py"
---

# The run of a project

## The flow

Core flow of `maruvan run` (direct mode): `runner.py` validates the project, registers it in
`storage.py`, opens a `PackageWriter` (BagIt, `.partial` then atomic rename), gives the strategy a
`JobContext` (HTTP session with WARC recording, events), writes entities and `maruvan.json`.

The job log (`joblog.py`, FR-JOB-10) taps the events of the run into `data/logs/maruvan.jsonl` and
is closed before the package is sealed.

A file that was dropped on a page (`dropped.py`, ADR-0073) lies in `.dropped/` of its project. `_forget_dropped` deletes it after
a capture that is finished, and only then: an interrupted one, or one that stopped at a limit, goes on with it. Nothing else beside a
project file may be deleted.

## Progress and limits

Progress (`events.ProgressKeeper`, FR-STR-17): the runner repeats the last progress of a strategy
every 2 s while it is quiet (`data.repeat`), not during a `wait` or `waiting`.

Limits (`limits.py`, FR-JOB-16): the runner maps `limits` onto the strategy's own options
(`max_items` to `max_pages`/`max_files`/`max_messages`/`max_entries`, the stricter of an explicit
option wins); a
capture whose `coverage.stopped_by` is a stop limit makes its job `awaiting_input`.

## Disk space and files that cannot be written

Free disk space (`diskspace.py`, FR-JOB-09): `DiskGuard` pauses a capture below a reserve of max(5
GB, 5%) (`MARUVAN_MIN_FREE_SPACE`, `0` in tests); `HttpSession`, tools and `ctx.disk_guard` wait on
it, and the dry run warns when the estimate does not fit.

A file that cannot be written (`writing.py`, NFR-REL-01): `Writes` of the recorder and of
`HttpSession` turns the first `OSError` into a `WriteFailed`, which is neither a `MaruvanError` nor
an `OSError`, and refuses every write after it. `start_warc` tries the file out before the first
request, because only the system knows how long a path may be. `_while_there` of the runner looks at
`ctx.write_failure` while a strategy runs and when it ends, so none can hide it; one with an
`except Exception` lets it pass (`Crawl.fatal`), or a resumed capture misses the page. Tests in
`tests/test_write_failure.py`.

Downloaded files have the `Writes` of `PackageWriter`: `save_file` and `move_file` put one under
`data/` and leave none that was cut, `writes.opened` is for a part that a strategy writes itself
(`storage.ftp`, whose `NETWORK_ERRORS` have every `OSError`). Never write a download with
`Path.open` or `os.replace`. An error of the source of the data is not one of the disk
(`gzip.BadGzipFile` is an `OSError` too). Such a failure keeps the partial capture, except when not
even the first WARC file could be made. Tests in `tests/test_write_failure_files.py`.

## Resume

Resume: a capture starts as `<dir>.partial` with `maruvan-resume.json`; a strategy with the
`resumable` capability keeps its state under `.tmp/` and continues when `ctx.resume` is true. WARC
files are never appended to after a restart; `repair_warc` cuts a broken tail.

When the strategy is done and the entities are written, the runner keeps its `RunOutput` in
`maruvan-resume.json` (`_save_output`), and a run that finds it only finalizes, also for a strategy
that cannot resume. `finalize` removes the state after the rename (`clear_state`,
`clear_leftovers`), so a folder is finished by its name (`package.UNFINISHED`), not by its manifest.

## What must be the same for a resume

A resume compares all options, defaults included, so a new option of a strategy makes the
interrupted captures of the version before `.abandoned`. It compares the source too (FR-JOB-06):
`target` of `maruvan-resume.json` has the masked address and the SHA-256 of `_one_spelling` of it,
or of the resolved `target.path` (`_source_of` of `runner.py`), and another one makes the capture
`.abandoned`; a state without `target` is of an earlier version and goes on. `checks_source` of a
strategy lets the address change: its `run` must then compare the source itself, and it runs again
even when the capture only was not closed; so far only `telegram.channel.mtproto` has it
(`_same_chat`). Tests in `tests/test_resume_address.py`.

`access` there has what `access_of` of `history.py` says of the credentials of the project. When only
they differ, `_open_capture` raises a `ConflictError` (exit 6) and leaves the capture as it is, because
only the user knows whether a new label is the same account; `checks_source` does not matter here, and
a state without `access` goes on. Tests in `tests/test_resume_credentials.py`.

The exception for options is `adjustable_options` of a strategy (FR-JOB-17,
`plugin_api.adjustable_options_of`): options it reads again in every run and that do not change what
is saved; the runner lets them differ, logs the change and writes the new values into
`maruvan-resume.json`.

`ctx.end_step()` (ADR-0064) ends a step of a combined strategy: it closes and registers the WARC files, and
`ctx.step_ended` makes the runner keep the partial capture when a later step fails, also when that step saved nothing.
