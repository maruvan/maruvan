# Wikis

Wiki strategies read a wiki through its API instead of crawling pages: page sources, the
revision history, files, and platform data such as an XML dump. Each platform has its own
strategy id under `wiki.`; find them in `maruvan describe --json` by their
`resource_types` (`website.mediawiki`, `website.dokuwiki`, `website.confluence`,
`website.xwiki`, `website.wikijs`).

## Choice: API or web copy

Detection recognizes the platform and gives a `website.<platform>` candidate. Both the wiki
strategy and the generic `web.site.http` apply to it, so there is a choice. Ask the user and
explain the difference:

- **Wiki API strategy:** sources and history, files with their metadata, a dump the platform
  can import back (MediaWiki XML). Best for preservation and migration. Does not keep the
  page layout as visitors see it.
- **Web copy (`web.site.http`):** pages as they look, replayable in ReplayWeb.page, but no
  sources and usually no history.

Both can be done as two projects if the user wants the content and the look.

## Options

Common options of wiki strategies control history (all revisions or only the latest, a cap
on revisions), files, caps on pages, bytes and duration, and a filter by namespaces or
spaces. Each platform adds its own: an API endpoint when detection did not find it, comments,
logs, objects. Read the exact names, types and defaults in `options_schema` of the chosen
strategy; set them with `--set` or under `strategy.options`.

Full history of a large wiki is big. When the estimate is large or unknown, write latest
revisions only, or a namespace filter, into the project and name it in the plan.

## Update a saved wiki

`maruvan run NAME --incremental` asks every page for its version and saves only new and changed pages, each
with its whole history, and files that are new or changed. `unchanged` in the `stats` of the manifest counts
the rest; do not report them as missing. The capture needs the ones before it. Offer a full capture when the
user wants to import the XML dump, which has only the pages of its own capture, or to find old versions that
an administrator removed.

## Access

These strategies read what an anonymous reader may read. If the API needs a login or the
wiki is private, the run exits with code 4; when only some pages are refused, it exits
with code 3 and `coverage` of the manifest lists them. Tell the user what is closed; there is no login
for wiki APIs in this version, unless `describe` shows an option for it. Never ask the user
for an API token or password to put into the project.
