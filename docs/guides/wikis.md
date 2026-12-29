# Wikis

[Русская версия](../ru/guides/wikis.md)

A web copy shows how a wiki looked. A wiki strategy saves what the wiki is made of: the
source text of every page, its old revisions with authors and dates, uploaded files and,
where the engine has them, comments. Maruvan talks to the API of the engine as an anonymous
reader ([ADR-0019](../adr/0019-wiki-strategies.md)).

| Engine | Strategy | Through |
|---|---|---|
| MediaWiki 1.16 and newer | `wiki.mediawiki.api` | Action API (`api.php`) |
| DokuWiki | `wiki.dokuwiki.api` | Export actions any reader may use (`doku.php?do=export_raw` and others) |
| Confluence Server, Data Center and Cloud | `wiki.confluence.api` | REST API v1, or v2 for Atlassian Cloud |
| XWiki | `wiki.xwiki.api` | REST API (`/rest`) |
| Wiki.js 2.x | `wiki.wikijs.graphql` | GraphQL |

## When to choose a wiki strategy

- You need the sources and the history, not only the rendered pages.
- You want to restore the wiki: the MediaWiki strategy writes an XML dump that MediaWiki
  imports.

A wiki strategy does not keep the look of pages. For the look, crawl the wiki with
`web.site.http` as well, in a second project. Detection offers both; the wiki strategy is
recommended.

## Quick example

```bash
maruvan detect https://wiki.example.org/
```

`maruvan detect` reads the page once, recognizes the engine by its markers and checks that
the API answers without a login. The candidate type is `website.mediawiki`,
`website.dokuwiki`, `website.confluence`, `website.xwiki` or `website.wikijs`.

Both the wiki strategy and `web.site.http` apply, so choose one:

```bash
maruvan project new https://wiki.example.org/ --policy recommended -o project.yaml
```

```bash
maruvan run project.yaml
```

## A project file

```yaml
maruvan: "1.0"
kind: project
name: example-wiki
title: Example Wiki
description: All pages of wiki.example.org with their history and uploaded files.
target:
  url: https://wiki.example.org/wiki/Main_Page
  type: website.mediawiki
  scope: site
strategy:
  id: wiki.mediawiki.api
  options:
    history: true
    files: true
    xml_dump: true
    namespaces: [0, 6, 14]   # articles, files, categories
```

## Options shared by all wiki strategies

| Option | Default | Meaning |
|---|---|---|
| `history` | `true` | Save every revision of each page; `false` saves only the current one |
| `max_revisions` | `0` | Newest revisions saved per page; `0` means all |
| `files` | `true` | Download uploaded files: images, media, attachments |
| `max_file_bytes` | 500 MB | Larger files are listed in `files.jsonl` but not downloaded |
| `payload_policy`, `payload_threshold` | `auto`, 100 MB | Where file bodies go: see [large captures](large-captures.md#where-big-files-go) |
| `max_pages`, `max_bytes`, `max_duration` | 10000, 5 GB, `12h` | Limits; a capture that reaches one ends as `partial` |

MediaWiki reads the history in batches; DokuWiki, Confluence and XWiki make a separate
request for each old revision. On a big wiki with a long history, `history: false` or
`max_revisions` makes the capture much faster.

## Engine-specific options

- **MediaWiki** ([reference](../reference/strategies.md#wikimediawikiapi)): `api_url` (found
  from the start page when empty), `namespaces` as numbers, `xml_dump` (on by default) — a
  MediaWiki XML dump that `importDump.php` loads, `logs` — the public log of moves,
  deletions, uploads and blocks.
- **DokuWiki** ([reference](../reference/strategies.md#wikidokuwikiapi)): `base_url` (the
  folder with `doku.php`), `namespaces` such as `wiki` or `projects:2024`. The remote API
  of DokuWiki is closed to anonymous users by default, so the strategy uses the index,
  revisions, raw export and media actions that any reader can call.
- **Confluence** ([reference](../reference/strategies.md#wikiconfluenceapi)): `base_url`
  with the context path, such as `https://example.atlassian.net/wiki`; `spaces` by key
  (empty: the space of the start URL, else all); `blog_posts`, `comments`; `api_version`
  (`auto` takes v2 for Atlassian Cloud, else v1). Pages are saved in the storage format
  (XHTML) with versions, labels and attachments. Only spaces open to anonymous users are
  visible.
- **XWiki** ([reference](../reference/strategies.md#wikixwikiapi)): `rest_url`, `wiki`,
  `spaces` with their nested spaces, `objects` (on by default) — blog posts, comments, tags
  and application data that many XWiki applications keep outside the page text. XWiki leaves the
  pages that you may not view out of its list without a word, so the capture reads on after them.
  Up to 3,000 closed pages in a row do not end the list; a longer run may, and the pages after it
  are missing then. The capture warns when a whole window of 100 pages was closed and others
  came after it: such a wiki may have longer runs too.
- **Wiki.js** ([reference](../reference/strategies.md#wikiwikijsgraphql)): `base_url`,
  `comments`, `rendered`. What a guest may read depends on the Guests group: without
  `read:source` the rendered HTML is saved instead of the source; without `read:history`
  only the current version is saved. A missing right is noted once in `site.json`.

## What you get

```
data/
├── api/api-*.warc.gz            every API exchange
├── wiki/site.json               what the API says about the wiki: name, version, namespaces or spaces
├── wiki/pages.jsonl             one line per page
├── wiki/revisions.jsonl.gz      one line per saved revision, with its source text
├── wiki/files.jsonl             one line per uploaded file
├── wiki/dump.xml.gz             MediaWiki only, with xml_dump: true
├── wiki/logs.jsonl.gz           MediaWiki only, with logs: true
├── files/                       the uploaded files
└── normalized/entities.jsonl.gz
```

To load a MediaWiki dump into another wiki, unpack it and run the maintenance script of
that wiki:

```bash
gunzip -k dump.xml.gz
```

```bash
php maintenance/importDump.php dump.xml
```

The captures are resumable: an interrupted run continues with the pages and files that are
not saved yet. See [interrupted and large captures](large-captures.md).

## Save the wiki again

Run the same project again and Maruvan makes a new capture, compares it with the earlier ones and
says what changed in the wiki (since 0.5):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

[`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff) lists them, and with `--text`
shows the words that changed. [`maruvan captures history NAME URL`](../reference/cli.md#maruvan-captures-history)
shows all versions of one page.

A page or a file is *gone* only when the capture read the whole list of the wiki and it was not in
it, or, for XWiki, when the wiki was asked about it and does not have it. These do not count as
deleted:

- pages and files that could not be saved, or that the project leaves out (`files: false`,
  `max_file_bytes`): the list still has them;
- everything, when `max_pages` or another limit cut the list short, or an answer was not a whole
  list;
- what lies outside `namespaces` or `spaces` when you narrow the project: the next capture of
  the whole wiki finds what was deleted there.

What the engines cannot tell:

- **XWiki**: its list leaves out closed pages without a word and may end too early, so the capture
  asks about each page of the earlier captures that is not in it, and saves those that open. A page
  is gone when XWiki has neither the page nor a version of it, an attachment when its page no longer
  has it. A page that was closed is not gone: XWiki does not tell whether it exists. Nothing is found
  in a wiki older than 7.2 or without page versions, nor for a page with `/`, `\`, `%`, `+` or `;` in
  its name.
- **DokuWiki** with `namespaces`: deleted pages are found, deleted files are not.
- **Confluence**: a page that was archived, or moved to a space that the project does not read, looks
  deleted. The same goes for a MediaWiki page moved to a namespace that the project leaves out. A
  space in `spaces` that is no longer there does not count: it may be closed.
- **Wiki.js**: deleted files are found only when guests may list the assets (`read:assets`).

See the [history of a project](../reference/storage-and-environment.md#history-of-a-project) for
the rules.

### Only what changed

Since 0.5 a run can leave out the pages and files that did not change:

```bash
maruvan run NAME --incremental
```

In the interface it is the button **Save only what changed**. The run reads the lists of the wiki again
and asks about every page, but only for what tells its version. For a page that did not change it does not
ask for the old versions, and its files are not downloaded:

| Engine | A page is the same when these are | Requests for such a page |
|---|---|---|
| MediaWiki | Title and number of the last revision | One for 50 pages |
| DokuWiki | Time of the current text. A DokuWiki before 2022 does not tell it: the text and the time of the version before it | One, or two |
| Confluence | Version, text, labels and comments | One for the page, more for comments and attachments |
| XWiki | Version, text and objects, tags and comments among them | One, in an old XWiki one more for the attachments |
| Wiki.js | Time of the last change, title, description, tags and comments | One, if the project saves comments |

A page that changed is saved with its whole history, as in a full capture: `pages.jsonl` and
`revisions.jsonl.gz` have only these pages, and so does the XML dump of MediaWiki. The viewers show the
whole wiki, and say which capture has a file.

Files are compared by the date, size and checksum that the wiki lists. DokuWiki lists none, and neither does
Wiki.js when guests may not list the assets: such a file is asked for with the version that the earlier
capture has (`ETag` or `Last-Modified`). If the wiki sends it again, this costs the traffic, but the same
content is not saved twice.

- An old version that an administrator removed or hid is not noticed while the page itself stays as it
  was. A full capture finds it, so make one from time to time.
- With other `history` or `max_revisions` the pages are saved again, because the earlier captures have
  other versions of them. The same goes for `files` of DokuWiki and `rendered` of Wiki.js.
- `max_pages` counts the pages that did not change too.
- To load a wiki into another one from an XML dump, make a full capture.

An incremental capture needs the captures before it, back to the last full one. `maruvan captures delete`
does not delete those without it. See
[incremental captures](../concepts/capture-package.md#incremental-captures) and
[when a run makes a full capture](../reference/cli.md#only-what-changed).

## Limits

- Anonymous access, unless the project lists
  [the cookies of your login](logins-and-certificates.md#cookies-from-your-browser)
  (since 0.2): then the wiki shows what your account sees. Pages whose
  source the wiki refuses (HTTP 401 or 403) are listed in `coverage.failed_pages` of the
  manifest, and the capture ends as `partial` with exit code 3; when the wiki refuses every
  page, the run exits with code 4. A site that refuses its API altogether, with a page
  instead of an answer of the API, blocks your network: exit code 7, see
  [Sites that block your network](websites.md#sites-that-block-your-network).
- When the wiki refuses one of its lists (HTTP 4xx or an error of its API), such as the pages of a closed
  namespace or space, the capture has the rest of the wiki. It ends as `partial` with exit code 3, and
  `coverage.failed_lists` names every such list with the reason. The history does not take the pages of these
  lists for deleted. For a `complete` capture, leave the list out in the options: `namespaces`, `spaces`,
  `files: false` or `logs: false`.
- When the wiki begins to refuse everything in the middle, the run ends with exit code 1, 4 or 8. The pages that
  were found stay, and the same command goes on. It asks again for the pages that the wiki refused in that run.
- The look of pages (skins, rendered HTML) is not saved, except the rendered HTML of
  Wiki.js. Crawl the wiki with `web.site.http` for it.
- Other wiki engines and documentation platforms are described in the
  [strategy catalog](../03-strategies.md) (in Russian); they are not built yet.

## Related

- [Websites and web pages](websites.md)
- [Strategy catalog, section 1.10](../03-strategies.md) (in Russian)
- [ADR-0019: wiki strategies](../adr/0019-wiki-strategies.md) (in Russian)
