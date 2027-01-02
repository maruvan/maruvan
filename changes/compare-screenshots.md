### Added

- **Screenshots of two captures side by side** (`maruvan serve`, FR-DIFF-05, ADR-0071). The tab **Changes** shows what a page that a browser
  recorded looked like in both captures, in one box that scrolls. `maruvan captures diff` names the files, also in `screenshots` of its
  `--json`. See [the guide](docs/guides/interface.md#see-what-changed).
- **How many items a project had at each capture** (`maruvan captures timeline` and a chart in the tab **Changes**, FR-DIFF-04, ADR-0071), all
  together or of one kind, with what each capture found. A click on the chart compares a capture with the one before.
