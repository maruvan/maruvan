### Added

- **Crawl profiles for 23 content management systems, forums and wikis** (`crawl_profile` of `web.site.http` and
  `web.site.browser`, FR-DET-14). The crawl recognizes the system, such as 1C-Bitrix, WordPress, Drupal or phpBB, from the
  first page of the site and does not follow links to logins, editing, searches, printed versions and sorted lists. Files
  of pages, pages of a sitemap and your start URLs are always saved. `maruvan run --dry-run` names the profile, and
  `maruvan detect` gives it as `cms`. See
  [sites of a content management system](docs/guides/websites.md#sites-of-a-content-management-system).
- Plugins can bring crawl profiles through the entry point group `maruvan.crawl_profiles`, and a project can have one of
  its own in a `.yaml` file.

### Changed

- **The next capture of an existing project may have fewer pages**, because `crawl_profile` is `auto` also in projects
  that do not name it. What it leaves out is in `skipped.tsv` with the reason `profile:` and the name of the profile, and
  does not count as deleted from the site. Set `crawl_profile: none` to crawl as before.
