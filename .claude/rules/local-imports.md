---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/takeout/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/mail/*.py"
  - "tests/takeout_fixture.py"
  - "tests/mail_fixture.py"
  - "tests/test_import_takeout.py"
  - "tests/test_import_mail.py"
---

# Imports of exports and mail

## The strategies

- `import.google.takeout` in `takeout/` (reads `target.path`, project format 1.1, ADR-0020; tests
  build exports in `tests/takeout_fixture.py`).
- `import.mail` in `mail/` (mbox, EML, EMLX, Maildir, PST through `readpst` found on `PATH`;
  entities are a generator over the SQLite state; tests use `tests/mail_fixture.py` and a fake
  readpst; readpst runs through the tool adapter).
