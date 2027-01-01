---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/web_site_http.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/web_site_browser.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/site_absent.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/site_unchanged.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/robots.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/htmlparse.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/htmltree.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/attributes.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/dupes.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/ignoresets.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/ignore_sets/*.yaml"
  - "packages/maruvan-strategies/src/maruvan_strategies/cms/*.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/cms/profiles/*.yaml"
  - "packages/maruvan-strategies/src/maruvan_strategies/filetypes.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/seeds.py"
  - "packages/maruvan-core/src/maruvan_core/crawlstate.py"
  - "packages/maruvan-core/src/maruvan_core/addresses.py"
  - "packages/maruvan-core/src/maruvan_core/encoding.py"
  - "packages/maruvan-core/src/maruvan_core/warcread.py"
  - "scripts/measure_crawl_memory.py"
  - "tests/crawl_site.py"
  - "tests/pages_fixture.py"
  - "tests/test_crawl_*.py"
  - "tests/test_web_site_http.py"
  - "tests/test_continue_partial.py"
  - "tests/test_link_rules.py"
  - "tests/test_www_host.py"
  - "tests/test_sitemaps.py"
  - "tests/test_robots.py"
  - "tests/test_adjustable_options.py"
  - "tests/test_blocks.py"
  - "tests/test_listed_websites.py"
  - "tests/test_incremental_websites.py"
---

# The crawl of a website (`web.site.http`)

`web.site.browser` is the same crawl with another way to get a page: see `browser.md` too.

## Start URLs and the host

`Crawl.home` (FR-CRW-20) gives a page link or a sitemap at the host with `www.` or without it the
host of the project, before every rule of the queue; targets of redirects, files of pages and the
addresses of earlier captures (`site_absent.py`) stay as they are. Tests in
`tests/test_www_host.py`.

The redirects of the first start URL are followed before the sitemaps are read (`_begin`), because
the scope grows with them; the page where they end waits for them (`_open_start`), so its links come
after the pages of the sitemaps, and is recorded with the date of its answer (`Captured.date`).
`add_seed` sets the mark `STARTED` back when a redirect makes the scope grow later, and `_crawl`
reads the sitemaps again. The mark `GROWN` has the number of the last link in `offsite` that was
judged before: when the queue is empty, `_take_back` judges the links up to it again, once for all
redirects, and `_take_saved_back` does it for one link when a continued capture reads its saved
page.

What `offsite` does not have, or not with its `hops`, waits in the table `held` for the same two
(`Frontier.hold`, `Crawl._release`): what scripts name outside the scope, files that
`external_requisites: false` leaves out, and the links of a page outside the scope (`outside` of
`_enqueue`, `page` of the row). It is no part of the coverage and is written only while a start URL
has not opened (`awaits_seed`, `seeds.opened`), so usual captures have none.

`seeds.target` of the frontier has where a start URL leads, `end_of` the last address; a dry run
asks with `follow_start`.

## Sitemaps

`Crawl.sitemap_urls` reads up to `MAX_SITEMAPS` sitemaps, each once (FR-CRW-21); those beyond go
into the table `offsite` as `sitemap_limit`, never into a list. Only pages that `scope`, `include`
and `exclude` keep count for `max_pages` (`_kept_pages`, `_judge_listed`); the first `OTHERS_LISTED`
others go into `offsite`, the rest are counted in the mark `OTHERS`, which `Frontier.skipped` adds.
`sitemaps_ended` is the limit that ended the reading, and `_sitemaps_due` says when a resumed
capture reads them again. All of these are of one reading: `sitemap_urls` sets them back, because
the scope may grow and the sitemaps are read twice. `parse_sitemap` raises `ValueError` for what is
not a sitemap, and `sitemap_warnings` names those that were not read. Tests in
`tests/test_sitemaps.py`.

## robots.txt

`robots.py` (FR-NET-06) reads robots.txt by RFC 9309 for `web.site.http`, `web.site.browser`,
`web.page.browser` and `telegram.channel.preview`; never use `urllib.robotparser`, which knows no
wildcards in Python 3.12. Tests in `tests/test_robots.py`.

## Rules that find links

The rules that find links have a version (`LINK_RULES` of `web_site_http.py`, kept in the frontier):
a resumed crawl that other rules started reads its saved pages again for links only
(`Crawl._reread`, FR-CRW-14), and takes back what they left out of the scope
(`Frontier.take_offsite`). Raise `LINK_RULES` when the rules find more links.

## The queue and traps

`web.site.http` declares `concurrency`, `max_bytes`, `max_duration` and `max_query_variants`. Its
trap guard counts the queued URLs of a path that have a query (table `variants` of the frontier,
counted again on resume, `Frontier.count_variants`), and `Crawl._retake` queues the URLs skipped as
`trap:query_variants` that the limit has room for. A URL skipped before it was queued keeps `cls`
NULL in the frontier.

`Crawl._enqueue` leaves a URL that the frontier knows alone (`Frontier.knows`) before the costly
checks, unless the project has hooks; `IgnoreRules` tries the patterns that begin with `^` only at
the start of a URL.

## Crawl profiles of a CMS (FR-DET-14, ADR-0063)

`cms/profiles/*.yaml` have the signs of a system and the rules for its sites; `cms.recognize` reads one page.
`Crawl._learn_cms` asks it about the page where the first start URL leads, in `_begin` before the sitemaps and in
`_follow` when a saved capture is read back. What it found is in the frontier meta `cms`, and `_recall_cms` gives it to
a resumed capture: the rules of a capture never change on the way, and one of an earlier version has none.

A lost page is worse than one that is saved twice. So `_of_profile` leaves alone files, pages of a sitemap, and start
URLs with their targets; a link that was left out is forgotten (`Frontier.forget_skipped`) when a sitemap or a start URL
names it later. `start_urls` uses `canonical(profile=False)`, so a start URL is the same before and after the crawl
knows the system. Patterns of a profile are for the path and the query (`^` is the start of the path).

A new profile needs its signs, addresses it leaves out and addresses it keeps in `tests/test_crawl_profiles.py`. Try its
patterns on the links of real pages before: five of the first ones were wrong or missed a kind of link.

`Crawl.query_variants` is the limit of the profile only when the project does not say `max_query_variants`: the options
go into the crawl with `exclude_unset`, so that `model_fields_set` tells.

## Faults of sites

Faults of sites (`tests/test_crawl_faults.py`): `join` of `htmlparse.py` and `Crawl.canonical` give
`None` for a link that is not an address, never an exception; a host is compared in punycode, and
`include`, `exclude` and the ignore sets see it in letters too (`readable_url`). `attributes.py`
reads the attributes of a tag for `htmlparse.py` and `htmltree.py`, because `HTMLParser` of Python
3.12 takes `&section=` for `§ion=`. The fingerprint of `dupes.py` has the links whose numbers
differ, without those to neighbours. What a site names is asked for through `Crawl._ask`: a public
site must not lead to an address of `maruvan_core/addresses.py`, by its number or by the name it
connects to.

## Refusals

The errors are in the rule `network.md`.

`web.site.http` (`Crawl._judge`) asks again for pages that opened before after `BLOCK_SIGNS`
refusals in a row and stops when they are refused too; the queue stays, and a resume asks the
refused URLs again.

## A run that is killed

What the runner keeps is in the rule `runs.md`.

A kill may come between any two steps (AC-04): `web.site.http` writes what belongs to one response
in one transaction (`Frontier.batch`).

`tests/test_crawl_kill.py` kills real runs and compares them with the site of `tests/crawl_site.py`.

## Going on from a partial capture

A finished capture is never reopened: `continue_partial` of `web.site.http` (FR-JOB-08) makes a new
capture that copies the WARC files of the latest `partial` one and reads them back through the crawl
(`warcread.py`, `Crawl._replay`) instead of downloading, then crawls the rest. `Crawl.earlier_capture` takes
only one made with the same credentials (`ctx.previous.access`, which a dry run and a run without a
storage have too).

## Memory

Memory of a crawl (NFR-PERF-06): what grows with the site is in the frontier and is read row by row,
never collected in a list: `cdx_rows` and `page_rows` go into `WebIndex.write(entries=, pages=)`,
`saved_entities` is the generator of `RunOutput.entities`, start URLs are read again from the
project (`Crawl.start_urls`) and looked up with `Frontier.is_seed`. The mark `STARTED` says whether
all start URLs and sitemaps are queued; when it is false, a resume queues them again (a frontier of
an earlier version has no mark and goes on with its queue). `tests/test_crawl_memory.py` measures
with `tracemalloc`.

## Known addresses that no link leads to

What a run saw beside the entities, as lines and areas (`checked.py`, the rule `history.md`).

`web.site.http` claims no area either (`site_absent.py`): when the queue is empty,
`Crawl._ask_about_known` queues the known addresses that no link led to (`via` is
`earlier_capture`), under the rules and limits of the project, and what opens is saved. `gone` is a
404 or 410 of this run (`_answered_before`: not one of the run before a resume or of a continued
capture) from a host whose last opened page opens once more (`_settle_known`). The tables `known`
and `checked` are in the frontier.

## Pages that did not change

`web.site.http` has no list to compare: `Crawl._ask` names the version of the earlier capture in its
request (`site_unchanged.py`: `EarlierSite.find` looks it up in the indexes of the chain, `restore`
gives the content behind a 304 or `None`, and then the page is asked for whole), and the answer is
an `Unchanged`, whose `came` is what the site sent. It becomes a revisit record, a line of the index
with `earlier`, and for a page or a document a line `same`.

## The crawl as a step of another strategy

`web_copy.py` (ADR-0064) subclasses `Crawl` and `BrowserCrawl` for a list of pages: `makes_entities = False` leaves
out the entities of pages and documents, so `EarlierSite(entities=False)` compares pages by their content only,
and `_disallowed_start` counts a start URL that robots.txt closes instead of stopping the crawl. A change of the
crawl runs `tests/test_cms_wordpress_hybrid.py` too.
