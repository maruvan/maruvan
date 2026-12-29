---
paths:
  - "packages/maruvan-core/src/maruvan_core/chain.py"
  - "packages/maruvan-core/src/maruvan_core/webchain.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/unchanged.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/*/unchanged.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/site_unchanged.py"
  - "tests/chain_fixture.py"
  - "tests/test_incremental*.py"
  - "tests/test_ui_incremental.py"
---

# Incremental captures

How a strategy finds what did not change is in the rule of the strategy.

## The chain

`chain.py` (FR-VER-02, FR-VER-08): an incremental capture and those it stands on. `base_of` finds
the chain that a run may go on from, or why it has to be full; `whole_entities` reads a capture
together with its chain (`HELD` marks an entity that another capture has), and everything that shows
a capture whole uses it; `dependents_of` is what `captures delete` asks. A line `same` names the
capture with the content, and the history takes that one (`_take_same`); a holder that is not here
is `away`, never `gone`.

The runner sets `ctx.previous.chain` for a strategy with the capability `incremental` and no option
of that name (`saves_changes_only`); a resumed capture keeps its mode. The catalog has the mode in
`captures.mode` (migration 0007).

A new file of a page that did not change has as `parent_id` the id that the page would have in this
capture (`page_capture` in its row): `_find_named` of `chain.py` and `_name_unchanged` of
`history.py` find the page, and in the same way what `attachments`, `author`, `thread_id` and
`reply_to_id` name.

## The index of a chain of websites

`webchain.py` has the format of `earlier` and `WholeIndex`, the index of a chain for a player:
`VirtualWacz` and `write_wacz` use it. wabac.js takes the parts of a page at the time of its record,
so an address has one version there: what repeats an original that changed gets a record of its own
(`write_repeats`), and what is missing is left out.

## Tests

Tests in `tests/test_incremental.py` (AC-25: a chain against full captures of the same random
history), `tests/test_incremental_websites.py` (the same for a site, with what a player finds, and a
real browser), `tests/test_incremental_wikis.py` (the same for eight wikis of
`tests/wikis_fixture.py`), `tests/test_incremental_wordpress.py` (the same for a blog of
`tests/blog_fixture.py`), all with `tests/chain_fixture.py`, and `tests/test_ui_incremental.py`.
