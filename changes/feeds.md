### Added

- **RSS and Atom feeds and podcasts** (`feed.rss`, ADR-0058). Give Maruvan the address of a feed, and it saves the
  entries with their text, authors, dates and categories, the episodes of a podcast and the other files that the
  entries attach, and the feed itself in WARC and as XML. It reads the older pages that a feed names (RFC 5005), goes on
  with an interrupted capture, and with `--incremental` downloads only new files. An entry that the feed
  drops is not shown as deleted. `maruvan serve` opens the capture as a list of posts, where an episode plays under its
  text. New options: `older_pages`, `max_entries`, `enclosures`. See [the guide](docs/guides/feeds.md).
- **`limits.max_items` of a project file counts the entries of a feed** (FR-JOB-16): it becomes `max_entries` there.

### Changed

- **The viewer of posts shows the files that go with a post and are not in its text**, after the text: a player for
  audio and video, a picture, or a link.

### Fixed

- The last line of `maruvan run` says "2 media" and "2 taxonomies", no longer "2 medias" and "2 taxonomys".
