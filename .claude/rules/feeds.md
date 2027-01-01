---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/feed/*.py"
  - "tests/feed_fixture.py"
  - "tests/test_feed_document.py"
  - "tests/test_feed_rss.py"
  - "tests/test_incremental_feed.py"
---

# Feeds (`feed.rss`)

ADR-0058. `tests/test_feed.py` and `tests/test_serve_feed.py` are about another feed: the viewer of
a channel (`maruvan_core/feed.py`, the rule `interface.md`).

## The parts

`feed/document.py` makes a `Document` with `Entry` and `Medium` from the bytes of a page, on the standard
`xml.etree` and without a request: it repairs what has one meaning, takes the `<!DOCTYPE>` out before
it parses, and gives the entries before an error with `problem`. `looks_like_feed` decides by the first
element; the detectors of files and of web pages (`detectors.py`) ask it too, and leave a feed alone.

`feed/pages.py` has `Reading`: which entries of a page are new, which page comes next, when to stop. The
run and the normalizer give it the same pages, so both get the same entries.

`feed/rss.py` is the strategy. All pages come first, then the files in the order of the entries, with the
state in `.tmp/feed.sqlite`. A page is saved as a WARC exchange and as `raw/feed/page-NNNN.xml`; the
entities are made at the end, from those files and from `raw/feed/media.jsonl`, by `FeedEntities`
of `feed/entities.py`, which `feed/normalize.py` uses too. What the normalizer needs has to be in
`pages.jsonl` or `media.jsonl`, with addresses masked: the address with a secret is only in the state.

## Files that do not come

404 and 410 are a line `gone` and no failure. `_lose` decides about a broken connection: a host that
answered before in this run, or when nobody answers, ends the run, which goes on with the same
command; a host that never answers is given up, because old episodes are often at a place that is gone. A
429 gives the host up too.

FR-CRW-02: `FeedClient.inside` is learned from the first answer. Only a feed inside the network of the
user may lead there, in its files, its older pages and its redirects.

## The history

`coverage.checked` is `[]`, never an area: an entry that left the feed is not gone. Without a whole
reading (`problems`, `max_entries`) it is `None`. `Earlier` of `feed/unchanged.py` compares an entry with
`mark_of` of `wordpress/unchanged.py`, and a file by what the feed says of it (address, type and size), which is
in `extra.declared`; without a size it makes a conditional request.
