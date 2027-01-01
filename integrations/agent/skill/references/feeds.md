# RSS and Atom feeds, podcasts

`feed.rss` saves the entries of a feed with their text, authors, dates and categories, and the files
that they attach: the episodes of a podcast, pictures, documents.

Detection knows a feed by its content: `feed.podcast` when it has audio or video, else `feed`. It needs the
address of the feed. For the page of a show or of a blog, ask the user for the address of its
feed, or look for `<link rel="alternate" type="application/rss+xml">` in the page; do not guess one.

## Before the run

- **A feed is not the archive of a site.** It usually has only the latest entries. Say so when the user wants
  everything: a crawl of the site, or `cms.wordpress.api` for WordPress, saves the rest. For the years to come, offer a
  schedule.
- **Size.** Read `estimate` of the dry run: `posts`, `files` and `bytes`. A podcast takes gigabytes. When a
  value is `null`, the feed has more pages than the dry run read, or gives no sizes: the fields that end in
  "at_least" say what is known. Name this in the plan, and propose `max_total_bytes` or `max_entries` for a
  large one. `enclosures: false` saves only the entries.
- **A personal address.** The feed of a paid podcast has the user's own links in it, and the capture keeps the feed as
  it came. Tell the user not to publish it.

Example: [../examples/projects/podcast.yaml](../examples/projects/podcast.yaml).

## Outcome

- `complete`: everything that the feed names is there, apart from files that the server says are gone (404, 410).
  `coverage.media` counts them.
- `partial` (exit code 3): read `message` and `coverage.skipped`. A file failed, the feed is damaged, an older page
  did not come, or a limit stopped the run. Say which files are missing when they are few.
- Exit code 8, "no RSS or Atom feed at …": the address is a web page. Ask for the address of the feed.

## Save it again

`maruvan run NAME --incremental --json` downloads only new files. An entry that is no longer in the feed
is not reported as deleted, because feeds drop old entries; it stays in the earlier captures.
