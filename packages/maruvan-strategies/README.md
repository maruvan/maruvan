# maruvan-strategies

Built-in strategies of Maruvan. Each strategy is registered through the
`maruvan.strategies` entry point group and uses the same plugin API as third-party
plugins (FR-STR-14).

| Strategy | Status |
|---|---|
| `file.http` | File by URL: redirects recorded in WARC, payload policy, checksums. Resume is not implemented yet |
| `web.site.http` | Website crawl without JavaScript: scopes page/prefix/host/domain, sitemaps, robots policy (ADR-0006) and Crawl-delay, per-host rate limits, trap guards, revisit records, dead-host detection, WACZ layout in `data/web/`. Resumable: the crawl state lives in SQLite and survives `kill -9` |

Detectors (`maruvan.detectors` entry points): `file`, `wordpress`, `telegram`, `yandex_disk`,
`google_drive` and the generic `web`. Detectors also recognize resources whose strategies are
not implemented yet, so `maruvan detect` already reports them.
