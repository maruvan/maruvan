---
paths:
  - "packages/maruvan-core/src/maruvan_core/catalog/**/*.py"
  - "packages/maruvan-core/src/maruvan_core/integrity.py"
  - "packages/maruvan-core/src/maruvan_core/annotations.py"
  - "packages/maruvan-core/src/maruvan_core/verify.py"
  - "packages/maruvan-core/src/maruvan_core/wal.py"
  - "packages/maruvan-cli/src/maruvan_cli/worker.py"
  - "tests/test_catalog*.py"
  - "tests/test_queue.py"
  - "tests/test_pause.py"
  - "tests/test_integrity.py"
  - "tests/test_annotations.py"
  - "tests/test_verify.py"
  - "tests/test_wal.py"
---

# Catalog, jobs and the worker

## The catalog

`catalog/`: the catalog `<storage>/maruvan.db` (ADR-0032), SQLite through SQLAlchemy 2 Core (no ORM,
portable SQL, ADR-0008), Alembic migrations in `catalog/migrations/versions/` applied on open (a new
revision also goes into `REVISIONS` of `db.py`; `tests/test_catalog.py` compares migrations and
`schema.py`); `jobs.py` records every registered run as a job (`JobRecorder`: an event sink plus a
thread for events, heartbeat and cancel) and holds the queue (`enqueue`, `claim`, `hold`, `settle`),
`index.py` the projects and captures, rebuilt by `maruvan reindex`; `backup.py` (NFR-REL-02) copies
it once a day to `<storage>/backups/` and restores a damaged one.

A catalog error never stops a capture.

## Queue and worker

`maruvan run --queue` queues a checked project; `maruvan worker` (`maruvan_cli/worker.py`) runs each
queued job as a `maruvan run` process with `MARUVAN_JOB_ID` and `MARUVAN_JOB_OWNER`, which records
the job under the worker's lease (`claimed_by`); tests in `tests/test_queue.py`. A lease also runs
out while the computer sleeps: `reap` gives a job whose process is still there one lease more,
`Beats` says when a heartbeat is due by both clocks, and `_take_back` returns a lost job to its run.

## Pause and cancel

Pause (FR-JOB-14): `jobs pause` and `jobs cancel --discard` set `cancel_requested_at` and
`stop_mode` (`pause`, `discard`) in the catalog; the run stops at its heartbeat, the job ends
`paused`, or the runner moves the partial capture to the trash; `jobs resume` queues it.

## Integrity checks

`integrity.py` (FR-STO-16): `check_due` checks captures not checked for 30 days as a job of kind
`verify` (no project, one at a time); `catalog/checks.py` keeps the last check of a capture in
`integrity_checks`, which `reindex` leaves alone; `damage_note` is the warning of `run`, `jobs` and
`worker`. The worker starts `maruvan verify --due` once a day; tests in `tests/test_integrity.py`.

## Annotations

`annotations.py` (FR-STO-15): what `maruvan annotations` takes as a target, and the export (schema
`annotations`); the rows are in `catalog/annotations.py`, are user data the folders do not hold, and
survive `reindex` and the deletion of their target. Tests in `tests/test_annotations.py`.
