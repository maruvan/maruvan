### Added

- **Videos open as the channel that they come from** (`maruvan serve`, FR-VIEW-50, ADR-0072). A capture of `video.ytdlp` shows the channel or
  the playlist and a grid of its videos, with filters by playlist and date, a search and several orders. A video has its player,
  description, subtitles, chapters, files and comments. A click on a chapter or on a line of the subtitles goes to its place. See
  [the guide](docs/guides/interface.md#watch-videos).
- **Open the web version** of a post (FR-VIEW-42): when the capture has the page of a post, as those of `cms.wordpress.hybrid` do, the
  post has a link to it as it looked, and the **Back** button of the browser returns.

### Changed

- How a capture is shown (**Show as**) is in the address of the page, so a link keeps it and **Back** returns to the view before.
  Another form opens at the same file, post or video, not at the beginning.

### Fixed

- Posts and documents in `maruvan serve` show the lines as their author broke them. Before, the lines of an address or a poem ran together.
