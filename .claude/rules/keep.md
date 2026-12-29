---
paths:
  - "packages/maruvan-core/src/maruvan_core/keep.py"
  - "packages/maruvan-core/src/maruvan_core/trash.py"
  - "ui/src/components/keep.tsx"
  - "tests/test_keep.py"
  - "tests/test_ui_keep.py"
  - "tests/test_trash.py"
---

# Captures that go: rules of `keep` and the trash

## Which captures stay

`keep.py` (ADR-0052, FR-SCH-06) has the section `keep` of a project: `plan_captures` says for every
capture why it stays (a rule, `only_copies`, `annotated`, `needed`, `proof`) or that it goes, and
`move_out` puts those into the trash (`reason` `keep` in `maruvan-trash.json`), never further. The
runner does it after the comparison (`_Job.thin_out`), and a failure there only warns;
`maruvan captures prune` does it at once.

The rules count all captures and once more only the complete ones; a damaged capture stops
everything (`blocked`). `History.last_copies` and `History.proofs` read `objects.whole` and
`objects.proved`.

Strategies ask only once about what is gone, so in a project with `keep` the runner writes a line
`gone` with `capture` and `since` into each new capture for all that is known to be gone
(`Previous.gone`, `_with_gone`), and `_judge_lost` takes such a line as confirmed: without it the
object would come back when the capture that found it leaves.

`Storage.lock(moving=True)` marks a short lock: others wait for it (`MOVE_WAIT`) instead of a
conflict. Tests in `tests/test_keep.py` (the rules, random projects against whole ones, real runs,
the commands, the API) and `tests/test_ui_keep.py`.

## The trash

Trash (`trash.py`, FR-STO-09): `captures delete` and `project delete` move folders under the project
lock to `<storage>/trash/<deleted>-<id>/` with `maruvan-trash.json`; `trash restore` moves them
back, `trash empty` deletes after a confirmation (`--yes` without a terminal); the catalog follows
through `sync_project` and `forget_project`.
