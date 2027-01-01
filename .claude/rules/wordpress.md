---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/wordpress/*.py"
  - "tests/wordpress_fixture.py"
  - "tests/blog_fixture.py"
  - "tests/test_cms_wordpress_api.py"
  - "tests/test_listed_wordpress.py"
  - "tests/test_incremental_wordpress.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/web_copy.py"
  - "tests/test_cms_wordpress_hybrid.py"
---

# WordPress (`cms.wordpress.api`, `cms.wordpress.hybrid`)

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

## Data and a web copy (`cms.wordpress.hybrid`, ADR-0064)

`wordpress/hybrid.py` runs the capture of `cms.wordpress.api`, calls `ctx.end_step()` and gives the crawl of
`web_copy.py` the addresses of the records (`.tmp/web-pages.tsv`, so a resumed run does not read the API
output again). `ListedCrawl` is `web.site.http` with `scope: page` and `makes_entities = False`: the entities are
those of the API only, and `extra.web_copy` of a post is the address that shows it (`wacz.saved_page`, through
redirects). The normalizer of both strategies is the same and reads `data/web/indexes/index.cdxj`.

- An address of another site is never asked (`other_site`): a plugin may send a post anywhere, also into the
  network of the user. Drafts are left out.
- The first refusal of the pages marks the step (`web_refused`) and raises, so that the partial capture goes on with
  the pages; the second one finishes the capture as partial with the data of the API.
- A post without a page makes the capture partial, except when robots.txt closes it. `coverage.web` is the coverage
  of the crawl, `no_web_copy` among the skipped is the number of records without a page.
- `web_copy.py` knows nothing of WordPress: another strategy that has the addresses of its pages takes it too.
