# maruvan-strategies

Built-in strategies of Maruvan. Each strategy is registered through the
`maruvan.strategies` entry point group and uses the same plugin API as third-party
plugins (FR-STR-14).

| Strategy | Status |
|---|---|
| `file.http` | File by URL (HTTP or anonymous FTP): redirects recorded in WARC, FTP files as `resource` records, payload policy, checksums. Resume is not implemented yet |
| `web.site.http` | Website crawl without JavaScript: scopes page/prefix/host/domain, sitemaps, robots policy (ADR-0006) and Crawl-delay, per-host rate limits, trap guards, ignore sets from grab-site (`global` and `nosortedindex` on by default, 13 more on demand, plus sets from plugins and project files), detection of duplicate pages, URLs from JavaScript, crawl hooks (`maruvan.crawl_hooks`), FTP directory trees, `#!` URLs of old AJAX sites, a pause while memory is short, seed redirects that extend the scope, requisites of requisites up to `requisites_depth`, lazy-load attributes, document encodings (WHATWG query encoding), optional external pages at depth 1, type filters and stream cut-off, session id removal, deferred retries, crawl logs in `logs/` of the WACZ, seeds files with `{1..N}` ranges, revisit records, dead-host detection, WACZ layout in `data/web/`. Resumable: the crawl state lives in SQLite and survives `kill -9` |

| `web.page.browser` | Pages recorded in a browser (ADR-0017): an installed Chrome or Edge through Playwright (the `browser` extra), every response written to WARC as received, ranges and large bodies fetched again whole over HTTP, POST bodies and their CDXJ keys, autoscroll, lazy images, `<details>`, "show more" selectors, media, full-page screenshot with a WebP thumbnail, optional PDF and DOM snapshot, robots policy for navigation, bot checks reported and not bypassed, WACZ layout in `data/web/`. Browser profiles with a login are not implemented yet |

Detectors (`maruvan.detectors` entry points): `file`, `wordpress`, `telegram`, `yandex_disk`,
`google_drive` and the generic `web`. Detectors also recognize resources whose strategies are
not implemented yet, so `maruvan detect` already reports them.

`src/maruvan_strategies/ignore_sets/` holds ignore sets copied from
[grab-site](https://github.com/ArchiveTeam/grab-site) under the MIT license; the license
text is in `LICENSE-grab-site` there.
