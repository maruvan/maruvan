### Added

- **One bandwidth limit for all captures** (FR-NET-07). `bandwidth: 2MB` in the settings file, or the variable
  `MARUVAN_BANDWIDTH`, says how much everything that Maruvan downloads on the computer may take in a second together,
  however many captures run. It holds for the browser, yt-dlp, wparc and ydiskarc too, and for Browsertrix Crawler on macOS and
  Windows; on Linux a warning says that it does not. A capture that runs takes a new value within seconds. The time estimate of a
  dry run knows the limit. See [Leave some of the line free](docs/guides/large-captures.md#leave-some-of-the-line-free).
