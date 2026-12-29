---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/wordpress/*.py"
  - "tests/wordpress_fixture.py"
  - "tests/blog_fixture.py"
  - "tests/test_cms_wordpress_api.py"
  - "tests/test_listed_wordpress.py"
  - "tests/test_incremental_wordpress.py"
---

# WordPress (`cms.wordpress.api`)

## The strategy

`cms.wordpress.api` in `wordpress/` (wparc through the tool adapter: `ping`, `dump` into
`data/raw/wparc/`, `getfiles` in `.tmp/wparc-files/` with a filtered, path-safe media list; flags of
wparc 1.0.9 only for that version; `find_endless` stops wparc before 1.0.10 on a route that ignores
`page`; `RouteLog.cut_short` finds a route that wparc left at an empty page before its last one,
reason `route_cut_short`; a login goes as a netrc file via `NETRC`, never in arguments; entities
with sanitized `content_html` from `content.py`; tests use the fake wparc and local site of
`tests/wordpress_fixture.py`).

## Records that a capture does not have

What a run saw beside the entities, as lines and areas (`checked.py`, the rule `history.md`).

`cms.wordpress.api` claims no area, because WordPress leaves records out of its lists without a
word: `wordpress/absent.py` asks the site about every record of `ctx.previous` (`previous.py`,
`History.known`: what the same strategy saw at the same address with no more rights) that the
capture does not have (`include=`, with a witness in every request), and each answer is a line;
`checked` in the coverage is `[]` when all have one, else `None`, which the runner leaves out.

## Records that did not change

`cms.wordpress.api` reads all lists in every capture (wparc is not changed) and leaves out what
`EarlierRecords` of `wordpress/unchanged.py` knows: `mark_of` compares the whole entity, but of a
medium only what tells its file, because plugins change the records of all files. `NotedRecords`
does the same for the normalizer from the lines `same`; `author` in a line is the author of a held
medium who is called otherwise now.
