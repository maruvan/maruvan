### Fixed

- **A file that the network cut is no longer saved as if it were whole** (`web.site.browser`, `web.page.browser`).
  The browser gives the half of a script as if it were all of it, and the capture kept that half without a word.
  Now a script, style sheet, image or font that did not come whole is fetched again over HTTP. If it does not come
  whole then either, it is not saved: a warning names it, and the number of errors counts it. A page of
  `web.page.browser` that did not come whole is a failed page now, not a complete capture without it. Captures made
  before may have such files: make a new one if a page of an old one looks broken.
- **Files that break off do not stop a crawl** (`web.site.http`, `web.site.browser`, FR-CRW-09). Two different files
  in a row whose answers broke off counted as a site that does not answer: the crawl paused, and after
  `max_host_outage` it gave the site up. Now only such a file is asked for again, and the crawl goes on.
