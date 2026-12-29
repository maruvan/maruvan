---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/wiki/*.py"
  - "tests/wiki_servers.py"
  - "tests/wikis_fixture.py"
  - "tests/test_wiki_*.py"
  - "tests/test_xwiki_list.py"
  - "tests/test_listed_wiki*.py"
  - "tests/test_listed_xwiki.py"
  - "tests/test_incremental_wikis.py"
  - "tests/test_refused_requests.py"
---

# Wiki strategies

## The framework

Wiki strategies `wiki.*` on the shared framework in `wiki/` (ADR-0019).

An error that ends a run keeps the capture once the wiki has named a page (`WikiCapture.run`).
`queue_refused` queues the pages again that the wiki did not give in that run: what made it refuse a
list may have made it refuse them too, and the next run would finish without them.

## What the lists prove

What a run saw beside the entities, as lines and areas (`checked.py`, the rule `history.md`).

`wiki.*` report them too (`_checked` of `wiki/base.py`): `list_pages` and `list_files` of an engine
return whether the list is known to be whole (`Listing.doubt` for an answer that is not), else the
area is a `part`, which proves nothing; `chosen` says what the project chose (`only`), and the
history keeps that for every object (`objects.chosen`, `_holds`).

XWiki never proves the end of its list (`PageList` of `wiki/xwiki_list.py` reads on after empty
windows, `tests/test_xwiki_list.py`), so `ask_about_known` asks about every known page that is not
in it (`wiki/xwiki_absent.py`): what opens is saved, `gone` is a 404 and an empty `/history` while a
saved page still has one, 401 says nothing.

## Pages that did not change

`wiki.*` ask every page for what tells its version (`find_unchanged`, `unchanged` of `WikiCapture`)
and compare the page as it would be with the entity of the earlier capture (`is_same_page` of
`wiki/unchanged.py`), before the old versions are asked for; a page that changed is saved with all
its history. `page_options` of an engine are the options that change what is saved of a page.
