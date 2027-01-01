# RSS and Atom feeds, podcasts

[Русская версия](../ru/guides/feeds.md)

New in 0.7. The strategy `feed.rss` saves a feed: its entries with their text, authors, dates and
categories, and the files that the entries attach, such as the episodes of a podcast.

A feed usually has only the last 10 to 50 entries, so one capture is not the archive of a site. Save
the feed on a [schedule](automation-and-agents.md#run-on-a-schedule): the captures together keep
every entry that was ever in it. For everything that a site has, crawl it with
[`web.site.http`](websites.md) or, when it is made with WordPress, use
[`cms.wordpress.api`](websites.md#a-wordpress-site-as-data-cmswordpressapi).

## Quick example

Give the address of the feed itself, not that of the site:

```bash
maruvan detect https://example.org/podcast/feed.xml
```

```bash
maruvan project new https://example.org/podcast/feed.xml -o podcast.yaml
```

```bash
maruvan run podcast.yaml --dry-run
```

```bash
maruvan run podcast.yaml
```

Maruvan knows a feed by its content, whatever its address or the type that the server names. A feed
with audio or video is a `feed.podcast`, any other is a `feed`. The dry run counts the entries, the
files and, when the feed gives their sizes, the bytes: a podcast with a few hundred episodes takes
many gigabytes.

## The project file

```yaml
maruvan: "1.0"
kind: project
name: example-podcast
title: Example podcast
description: The episodes of the Example podcast from its RSS feed.
target:
  url: https://example.org/podcast/feed.xml
  type: feed.podcast
  scope: channel
strategy:
  id: feed.rss
  options:
    max_total_bytes: 20GB
```

- `enclosures: false`: only the entries, no files.
- `skip_types`, `accept_types`: which files to save, by category, MIME type or extension:
  `skip_types: [video]`, `accept_types: [audio, .pdf]`.
- `max_file_bytes`: skip files larger than this.
- `max_total_bytes`: stop after so many bytes of files. The newest entries come first.
- `max_entries`: stop after so many entries.
- `older_pages: false`: read only the address of the project. By default Maruvan also reads the
  pages with older entries that a feed names
  ([RFC 5005](https://www.rfc-editor.org/rfc/rfc5005)), as many as there are.
- `payload_policy`, `payload_threshold`: [where file bodies go](files-and-storage.md#where-file-bodies-go).
  The threshold is 20 MB here, so an episode is usually stored once, in `data/files/`.

## What is saved

- RSS 0.9x, 1.0 and 2.0, Atom 0.3 and 1.0, with the extensions for podcasts and for media.
- **Entries** as `post`, with their text as safe HTML, the address, the author, the dates and the categories;
  the number of an episode, its season and its length. An entry is known by the id that the feed
  gives it (`guid`, `id`), else by its address.
- **Files**: enclosures, files of Media RSS (of one film in several sizes only one), the covers of the
  feed and of the entries.
- **The feed itself** as it came, every page of it, in WARC and in `data/raw/feed/`.

The pages of the entries on the site are not saved. When a feed has only the beginning of each text,
save the site too. Pictures inside a text become links, unless the feed also names them as files.

Many feeds are not valid XML. Maruvan repairs what has one meaning, such as a bare `&`. When a feed
breaks off or cannot be repaired, the entries before the error are saved, and the capture is `partial`
and says why.

In the package:

| Path | Contents |
|---|---|
| `data/api/feed-*.warc.gz` | Every exchange with the servers, redirects included |
| `data/files/` | The attached files |
| `data/raw/feed/page-0001.xml`, … | The pages of the feed |
| `data/raw/feed/pages.jsonl` | One line per page: its address, its file, what was wrong with it |
| `data/raw/feed/media.jsonl` | One line per file that the feed names: what the feed says of it and what became of it |
| `data/logs/skipped.tsv` | The files that are not in the capture, with the reason |
| `data/normalized/entities.jsonl.gz` | The feed (`channel`), entries (`post`), files (`media`) and categories (`taxonomy`) |

`maruvan serve` opens the capture as a list of posts; an episode plays under its text. See
[read a blog](interface.md#read-a-blog).

## Files that do not come

- A file that the server says does not exist (404, 410) is left out, and the capture stays `complete`:
  another run would not bring it.
- Any other failure leaves the file out and makes the capture `partial`. So does a web page that
  comes in place of an episode.
- A server that never answers is asked once; the rest of its files are left out. Old episodes are
  often at a place that is gone.
- When the connection itself breaks, the run ends and keeps what it has: the same command
  goes on with it.
- A file of a public feed is never fetched from your computer or your local network, whatever address the
  feed gives.

## Save the feed again

```bash
maruvan run podcast.yaml --incremental
```

Such a run reads the feed as a whole and downloads only the files that are new. An entry is saved
again when its title, its text or its files changed. In the interface it is the button **Save only what
changed**.

A file counts as the same when the feed gives the same address, type and size. When it gives no
size, Maruvan asks the server whether the file changed. A file that was replaced by another of the
same size is not noticed; a full capture finds it.

**An entry that is no longer in the feed is not deleted** for the history of the project: feeds drop
old entries all the time, and nothing tells them from one that the author removed. The entry stays in
the captures that have it. Only a file that the server says is gone counts as gone.

## Limits

- No feeds behind a login.
- **Do not publish the capture of a feed with a personal address**, such as that of a paid podcast. Maruvan
  masks [secret parameters](../concepts/safety-and-ethics.md#secrets) in the addresses that it writes
  itself, but the feed is saved as it came, with your personal links to the episodes in it.
- No comments of the entries, even when the entry names a feed with them.
- Maruvan does not look for the feed of a site: give its address. Sites name it in the source of
  the page as `<link rel="alternate" type="application/rss+xml">`.
- `robots.txt` does not apply: a feed is made for programs.

## Related

- [Automation: captures on a schedule](automation-and-agents.md#run-on-a-schedule)
- [Interrupted and large captures](large-captures.md)
- [Options of `feed.rss`](../reference/strategies.md#feedrss)
