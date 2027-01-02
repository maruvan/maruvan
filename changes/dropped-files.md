### Added

- **Files are imported in the interface** (`maruvan serve`, FR-UI-14, ADR-0073). Drop them on any screen, or choose them with a
  button. The links of a list (TXT, CSV, bookmarks) go into the field. Web archives (WARC, WACZ) become projects, each file or
  all of them as one, and packages of `maruvan export --format bagit` go into their project. Maruvan deletes its copy of a file
  when the capture is finished. See [the guide](docs/guides/interface.md#import-files).
