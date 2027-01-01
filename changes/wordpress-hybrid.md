### Added

- **WordPress sites as data and as they look, in one capture** (`cms.wordpress.hybrid`, FR-STR-10). It saves posts, pages,
  comments and media through the REST API, as `cms.wordpress.api` does, and then a web copy of every post and page by the
  addresses of the API, without the archives that repeat them. Categories, tags and authors are an option, and so is a
  real browser for sites that JavaScript builds. When the site refuses its pages, the data stay. See
  [data and a web copy](docs/guides/websites.md#data-and-a-web-copy-cmswordpresshybrid).
- Strategies of plugins can have several steps in one capture: `ctx.end_step()`.
