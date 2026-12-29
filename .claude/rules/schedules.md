---
paths:
  - "packages/maruvan-core/src/maruvan_core/schedule.py"
  - "packages/maruvan-core/src/maruvan_core/scheduler.py"
  - "packages/maruvan-core/src/maruvan_core/notify.py"
  - "packages/maruvan-core/src/maruvan_core/connection.py"
  - "packages/maruvan-core/src/maruvan_core/catalog/schedules.py"
  - "packages/maruvan-core/src/maruvan_core/catalog/notifications.py"
  - "packages/maruvan-cli/src/maruvan_cli/worker.py"
  - "ui/src/screens/Monitoring.tsx"
  - "ui/src/components/schedule.tsx"
  - "ui/src/components/notices.tsx"
  - "tests/test_schedule*.py"
  - "tests/test_notifications*.py"
  - "tests/test_ui_schedules.py"
  - "tests/test_ui_notifications.py"
---

# Schedules and notifications

## The section `schedule`

`schedule.py` (ADR-0050, FR-SCH-01…03) is the arithmetic of the section `schedule` (`Every`, `Cron`,
`Window`, in local time over a change of the clocks) and `set_schedule`, which writes it with the
comments kept (`project_edit.py`).

## What is due

`scheduler.py` reads the stored `project.yaml` files: `Scheduler.tick` puts what is due into the
queue as jobs of origin `schedule`, `decide` has the rules (missed runs are one, a busy project
skips, a closed window waits), and `overview`, `about` and `change_schedule` are for the CLI and the
interface. The file says when; the table `schedules` (`catalog/schedules.py`, migration 0008) has
only how far it got, and `advance` writes that and the job in one transaction, so two workers may
look at once. `not_before` and `not_after` of a job are its window.

A pause is `.maruvan-schedule.json` in the project folder; `maruvan import` leaves one in a project
of somebody else, and `_new_schedule` of the MCP server names a new schedule in its question
(`_new_keep` new rules of `keep`).

The worker ticks when `Scheduler.due` says so, retries scheduled jobs after a failure of the
network, and takes only jobs without `needs_network` while `connection.online()` is false
(FR-NET-08; it asks the system for a route and sends nothing). `tick`, `overview` and `about` take
the time and the zone, so the tests turn the clock: tests in `tests/test_schedule.py`,
`tests/test_scheduler.py` (a year of random schedules), `tests/test_schedule_run.py` (AC-26, real
runs) and `tests/test_ui_schedules.py`.

## Notifications

`notify.py` (ADR-0051, FR-SCH-04) has the section `notify` of a project: `Rules.of` gives what
counts (without the section a project with a schedule tells of everything), `judge` says for the
counts of a capture whether they are told, and reads both versions of the changed objects only for
`text` (`text_share` of `versions.py`), for a minute at most.

`catalog/notifications.py` (migration 0009) has the rows, of kinds `changes`, `failed` and
`damaged`: `record_changes` writes the first in the transaction of the counts, `settle` the second
for jobs of origin `schedule` (`tell_ended` of `reap` when the worker is gone; `jobs.told`),
`record_check` the third; unread failures of a project are one row (`times`).

`page_notifications` with `every` is the list of the page Monitoring: captures with changes that
nobody was told of are in it too. A capture is earlier by `started_at`, then `id` (`_made_before`).
`Worker.told` has what the runs told. Nothing is sent anywhere, and a project file must never name
an address or a command for it. Tests in `tests/test_notifications.py` (the rules),
`tests/test_notifications_run.py` (real runs, the commands, the API) and
`tests/test_ui_notifications.py`.
