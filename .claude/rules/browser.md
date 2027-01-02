---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/browser.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/browser_page.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/web_page_browser.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/web_site_browser.py"
  - "packages/maruvan-strategies/src/maruvan_strategies/web_page_normalize.py"
  - "packages/maruvan-core/src/maruvan_core/routes.py"
  - "tests/app_site.py"
  - "tests/browser_fixture.py"
  - "tests/test_browser_*.py"
  - "tests/test_web_page_browser.py"
  - "tests/test_web_site_browser.py"
  - "tests/test_routes.py"
---

# Browser strategies

## The browser

Browser strategies need the optional `browser` extra (Playwright); `browser.py` launches an
installed Chrome or Edge and never downloads a browser by itself.

Obscura and Lightpanda were tried in place of Chrome, over CDP, and lose pages and images: see
`docs/research/light-browsers.md` before trying a light browser again.

## Recording a page

Browser recording (`web_page_browser.py`, ADR-0017): Playwright `response` events are written to
WARC as they arrive; bodies come decoded, so `Content-Encoding` is dropped; ranges and large bodies
are fetched again over HTTP. So is a file that did not come whole. Chromium gives the half of a script
as if it were all of it, and only `request.failure` tells (`is_cut_off`). It gives text decoded and
without its byte order mark, so the length says something only for images and fonts. Of a script that
stalls it reports no answer at all: `Traffic.give_up` takes what is still in flight when the page is
closed. Browser tests skip themselves when no browser is available.

## Crawling a site

Browser crawl (`web_site_browser.py`, `web.site.browser`, ADR-0056): `BrowserCrawl` is `Crawl` of
`web_site_http.py` with another way to get a page, so a rule of the crawl is changed there, once for
both. `browser_page.py` has what it shares with `web.page.browser` (`Session` starts the browser,
`Traffic` collects the answers of a tab, `behave` scrolls). A `Visit` is one tab for one address:
its answers wait in temporary files and go into WARC, index and frontier in one transaction, with
the date they came (`date` of `warc.py`); the table `loaded` of the frontier has what is stored
already. Its redirects are judged by the rules of the project, one document after the other. What is
not HTML, large files and what a page names without loading it come over HTTP, with the cookies of
the browser (`HttpSession.follow_browser`).

Requests are intercepted (`context.route`) only for `robots_policy: all`, because that turns the
cache of the browser off. `_open` waits for the page and for its crash at once. The normalizer
(`WebSiteBrowserNormalizer`) takes the texts from `raw/browser/pages.jsonl`. Tests in
`tests/test_web_site_browser.py` use `tests/app_site.py`.

## Addresses after the `#`

An address after the `#` (`parse_html(routes=True)`) is a page. `route_of` of
`maruvan_core/routes.py` is the only rule for that: `normalize_url` keeps a route, detectors get the
link without it (`ProbeContext.route`), `web.page.browser` opens it, `_check_route` of `project.py`
warns when a strategy without a browser should, and no request, record or index has it. Tests in
`tests/test_routes.py`.
