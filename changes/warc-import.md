### Added

- **Web archives of other programs: WARC and WACZ** (`import.warc`, ADR-0059). `maruvan import site.wacz` makes a project
  with a capture of a file that wget, grab-site, Heritrix, Browsertrix or ArchiveWeb.page wrote, and of a folder with
  such files, also of WARC files that are packed with xz. The records stay as they are, a new index is made from them, and the pages and documents are found
  by `maruvan search` and opened by `maruvan view` as those of a crawled site. A damaged file is read over its damaged
  places, and wrong checksums are told. The command says when recorded requests have cookies or passwords. See
  [the guide](docs/guides/local-imports.md#web-archives-importwarc).
- `maruvan cite` says when an imported web archive was recorded, and not only when it was imported.

### Fixed

- `maruvan cite` no longer gives the path of a local file as the address of an import that has none.
