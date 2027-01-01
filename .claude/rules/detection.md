---
paths:
  - "packages/maruvan-core/src/maruvan_core/detect.py"
  - "packages/maruvan-core/src/maruvan_core/drafts.py"
  - "packages/maruvan-core/src/maruvan_core/linklists.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/detectors.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/*/detectors.py"
  - "scripts/measure_detection.py"
  - "tests/fixtures/reference-links.yaml"
  - "tests/test_detect*.py"
  - "tests/test_reference_links.py"
  - "tests/test_strategy_ranking.py"
  - "tests/test_save_sources.py"
  - "tests/test_section_scope.py"
  - "tests/test_wiki_detect.py"
  - "tests/test_project_new*.py"
---

# Detection and recommendation

## Detection and drafts

Detection (`detect.py`) runs detectors from the `maruvan.detectors` entry points with a request
budget, at the per-host rate and through the `network` settings of a capture (`netconfig.py`,
FR-DET-17), then assesses installed strategies; `drafts.py` chooses a strategy (ambiguity without
`--policy` is exit code 2) and drafts `project.yaml`.

The scope `page` is what the address itself shows (`_at_address`, FR-AGT-09): a home page or a post
without a strategy of its own becomes a `web.page`, a channel or folder is refused;
`cite --collection` cites the result. Tests in `tests/test_save_sources.py`. The scope `section`
(`_section_at`, FR-CRW-22) is that page and the pages under it: `section_options` gives
`scope: prefix` and, for an address without a slash at the end, an exact `include`; the target stays
`site` in the file. Tests in `tests/test_section_scope.py`.

The first candidate is what the link is called, and what the policy `recommended` takes (ADR-0067).
`_is_site` tells the address of a site from that of a page: a home page wherever it leads, and the
address that a detector with a `platform` gives its site (`attributes.base_url` when the canonical
address is that of a page, as in Confluence). A link with a route after the `#` names a page. Tests in `tests/test_detect_order.py`.

`tests/fixtures/reference-links.yaml` has real links with what they are, and
`scripts/measure_detection.py` recognizes them (AC-02, NFR-PERF-03). After a change of a detector run it
with `--type` of what it finds; a new type gets links there, and what they are is found out without
Maruvan. An `HTTP_PROXY` that nobody serves makes links with `http://` unreachable.

The first answer has the timeouts of a capture (`request_timeout`), what follows ends with
`PROBE_DEADLINE_S`. `is_bot_check` takes a check that answers 200 for a refusal.

## Recommendation

Recommendation (FR-STR-04, FR-STR-15, FR-STR-16): `assess` returns a `Rating` (completeness, speed,
access, reliability; `RATING_WEIGHTS` make the score), warnings as `{"ru", "en"}` texts and
`estimate.requests` counted from the numbers of the candidate, never by new requests; the core adds
`duration_s`. `pros` and `cons` are class attributes in ru and en, what depends on the candidate
comes from `assess`; `detect(language=…)` picks the language, the CLI and MCP pass
`locale_language()`. `tests/test_strategy_ranking.py` checks both languages of every built-in
strategy and who is recommended: add a new strategy to its `CANDIDATES`.

FR-DET-13: `PageInfo.javascript` of `detectors.py` says why a page looks empty without scripts, the
candidate gets `attributes.rendering`, and `needs_browser` of `web_site_http.py` reads it in
`assess`. `attributes.cms` is the crawl profile that `cms.recognize` finds (FR-DET-14, see `crawl.md`).
Every website has two strategies, so a choice is needed; `_kept_strategy` of the runner
lets a project file without `strategy.id` go on with the strategy of its stored copy.
