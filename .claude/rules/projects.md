---
paths:
  - "packages/maruvan-core/src/maruvan_core/project.py"
  - "packages/maruvan-core/src/maruvan_core/project_edit.py"
  - "packages/maruvan-core/src/maruvan_core/templates.py"
  - "packages/maruvan-core/src/maruvan_core/upgrade.py"
  - "packages/maruvan-core/src/maruvan_core/transfer.py"
  - "packages/maruvan-core/src/maruvan_core/rename.py"
  - "packages/maruvan-core/src/maruvan_core/project_templates/*.yaml"
  - "ui/src/screens/Settings.tsx"
  - "ui/src/change.ts"
  - "tests/test_project*.py"
  - "tests/test_templates.py"
  - "tests/test_rename.py"
  - "tests/test_ui_settings.py"
  - "tests/test_ui_templates.py"
---

# Project files

## Templates and upgrades

`templates.py` (ADR-0054, FR-PRJ-11): a template is a project file with `kind: template` and without
`id`, `name` and `target`; built-in ones in `project_templates/` (their texts are in the three
catalogs too), those of the user in `templates/` beside the settings file. `fill` puts the sections
of one into a draft as texts, with their comments: options of the user win, `only_options` is for
the form of the interface, which shows them all. `_check` validates a template as a project that has
its sections.

`upgrade.py` (FR-PRJ-13) is `maruvan project upgrade`: so far only the line `maruvan:` changes, a
real migration goes into `upgraded`; a stored file changes under the lock, and `_still_in_sync`
keeps the user's own file from a conflict.

`create_project` of the MCP server pauses the schedule of what an agent stores (`_held` of
`mcp/server.py`, `paused_by` gives `agent`) until the user says yes to the question that names it;
`_runs` are the sections that count. Tests in `tests/test_templates.py` (AC-29) and
`tests/test_ui_templates.py`.

## Changing a file

`project_edit.py` (ADR-0055, FR-PRJ-03) is the only writer into a project file that somebody wrote:
`rewrite` compares the text with what is wanted and changes only the lines that differ (`_Edit`,
over the nodes of ruamel), reads the result again, and falls back to the library (`_written_anew`),
whose result is checked too. `change_stored` of `transfer.py` changes a stored file: `expected` is
the SHA-256 that the edit was made from (`FileChanged`), and `id`, `name` and `collection` never
change there. `Storage.register(source=)` leaves the stored copy alone when it is what runs, so that
the user's own file does not undo an edit (FR-PRJ-15). Tests in `tests/test_project_edit.py` (random
files and edits), `tests/test_project_settings.py` (AC-29, the API) and `tests/test_ui_settings.py`.

## Renaming

Renaming (`rename.py`, FR-PRJ-12): `project rename` moves the folder, writes `name:` into the stored
copy (and `--file`), records the old name in `<collection>/renamed.json`, which `Storage.register`
checks (exit 6 unless `--force`), and moves trash records along.
