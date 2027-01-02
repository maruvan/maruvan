### Added

- **Large JavaScript sites with Browsertrix Crawler** (`web.site.browsertrix`, ADR-0068). Maruvan runs the crawler of
  Webrecorder in a container of Docker or Podman and makes an ordinary capture from what it saves: pages with the title and text that the
  browser showed, videos, endless feeds. Scope, `include` and `exclude`, ignore sets, crawl profiles and limits mean the same as in
  `web.site.http`. An interrupted capture goes on from its queue. It is recommended for JavaScript sites with more than 10,000 pages when it is
  ready on your computer. Files that did not come whole are named in a warning. It has no login: use `web.site.browser` for that. See
  [the guide](docs/guides/websites.md#crawl-a-large-site-with-browsertrix-crawler-websitebrowsertrix).
- **Tools in a container** (FR-TOOL-06). `maruvan tools status` and `maruvan describe` find Docker or Podman, and
  `maruvan tools install browsertrix-crawler` downloads the image, about 1 GB, after your yes. `MARUVAN_CONTAINER_ENGINE`
  chooses the engine. See [the command](docs/reference/cli.md#maruvan-tools-install).
