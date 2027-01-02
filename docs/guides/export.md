# View and export

[Русская версия](../ru/guides/export.md)

Every capture is already a BagIt bag in open formats: you can copy its folder from the
storage as it is. `maruvan export` packs a capture into one file for sharing, for a web
archive player or for data analysis, or builds a static HTML view that opens in any
browser.

| Format | File | What it holds | For |
|---|---|---|---|
| `bagit` (default) | `.zip` | The whole BagIt bag of the capture, in one top-level folder | Long-term storage, handing over to an archive |
| `wacz` | `.wacz` | The web part, `data/web/`, as WACZ 1.1.1 | Web archive players such as ReplayWeb.page |
| `jsonl` | `.jsonl` | The normalized entities, one JSON object per line | Analysis, search, import into other tools |
| `csv` | `.csv` | The normalized entities, one row per entity | Spreadsheets, quick analysis |
| `html` | a folder, or `.zip` | A static HTML view of the entities with local copies of media and files | Reading the archive in a browser, without Maruvan and without network |

## View a capture

`maruvan view` opens a capture in your browser, without a network and without an export
(since 0.3):

```bash
maruvan view example-news
```

A saved website opens as a site in ReplayWeb.page: links lead to the saved pages, and the
**Pages** button lists all of them, with a search by address and title, and with small pictures of
the pages when a browser recorded them (since 0.4). A link to `https` opens
the page saved under `http` when only that one is in the capture, and the other way round, and so
does a link to the site with `www.` or without it (since 0.5); "Page Not Found" means that the
capture has none of them. A link to a frame of the site, such as from a
table of contents to the text beside it, opens in that frame; a link to a new window, also one
that a script opens when you click, opens in place of the page. A link to a place in a page
(`#place`) shows that place, also when the text is in a frame of the page. This needs the `view`
extra, see [installation](../getting-started/installation.md#optional-replaying-saved-websites).
Channels, mail, wikis and folders open as the [static HTML view](#static-html-view), and need
nothing. `--static` shows a website that way too, `--replay` the web copy of a channel.

The view works until you press Ctrl+C. It is only for this computer, but anyone on it who has
the address can see the capture while the command runs. The capture is not changed.

Saved pages can hold scripts of anyone, so they run apart from everything else: on an address
of their own, in a frame that cannot leave the page, and without requests to other hosts.
Two things to know:

- A page written to attack this view could still send the contents of the same capture out
  over WebRTC, which browsers do not let a page policy forbid. It cannot reach your other
  captures or anything of Maruvan.
- The browser keeps a cache of what you viewed after the command stops. To leave nothing
  behind, open the address of `maruvan view --no-open` in a private window (not in Firefox:
  its private windows cannot replay sites).

## Choose the capture

```bash
maruvan export example-news --format wacz
```

The target is one of:

- a project name: the latest finished capture of the project;
- a capture id such as `cap_01M8XD0VM8EYA7FJSX008WZ8Q4` (see `maruvan captures list`);
- the path of a capture folder.

`--collection` picks the collection when the project name is not unique, `--storage`
points at another storage. Interrupted captures cannot be exported until they finish.

An [incremental capture](../concepts/capture-package.md#incremental-captures) (since 0.5) has only what
changed. As BagIt, JSONL or CSV it is exported as it is, with a warning that names the captures that have
the rest. The WACZ and the HTML view are whole: they take what did not change from those captures, and warn
only when one of them is not in the storage. A page that did not change has the date of the capture that
saved it.

## Choose the file

Without `-o`, the file goes to the current folder as `<project name>-<capture time>.zip`,
`.wacz`, `.jsonl` or `.csv`; the HTML view becomes a folder
`<project name>-<capture time>-view`. With `-o`, it goes where you say (but never inside
the capture itself: a finished package is not changed):

```bash
maruvan export example-news --format bagit -o exports/example-news.zip
```

The file is written under a temporary name and renamed when complete, so a failed export
leaves no half-written file.

## WACZ

```bash
maruvan export example-news --format wacz -o example-news.wacz
```

WACZ is available for captures with a web part: `web.site.http`, `web.site.browser`, `web.site.browsertrix`, `web.page.browser` and
`telegram.channel.preview`. The web part of the package is already laid out as WACZ
(`archive/`, `indexes/index.cdxj`, `pages/pages.jsonl`, `datapackage.json`), so the export
only zips it; WARC files and indexes are stored uncompressed inside the ZIP, as the format
requires. For other captures the command stops: they have no web part.

To view it, open the file in [ReplayWeb.page](https://replayweb.page): the site opens as it
was, offline, in your browser. To look at it on this computer no export is needed: see
[View a capture](#view-a-capture).

To check the file, use py-wacz, the reference validator:

```bash
pip install wacz
```

```bash
wacz validate -f example-news.wacz
```

Exports of Maruvan pass this check; the test suite runs it.

## BagIt ZIP

```bash
maruvan export example-news --format bagit -o example-news.zip
```

The ZIP holds the bag with its manifests, `maruvan.json`, `project.yaml`, `README.txt` and
`data/`. Already compressed files (`.warc.gz`, `.gz`, `.zip`) are stored without
recompression. To check the bag after unpacking, use `maruvan verify` or bagit-python:

```bash
unzip example-news.zip
```

```bash
maruvan verify 20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4
```

```bash
bagit.py --validate 20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4
```

### Move a capture to another computer

The ZIP is also the way to move a capture. On the other computer, `maruvan import` checks it
and puts the capture into the project with the same id, or makes that project
(since 0.2):

```bash
maruvan import example-news.zip
```

See [`maruvan import`](../reference/cli.md#maruvan-import). Move an incremental capture together with the
captures that the export names, in any order.

## JSON Lines

```bash
maruvan export example-news --format jsonl -o example-news.jsonl
```

This is `data/normalized/entities.jsonl.gz` unpacked: one entity per line — pages, files,
folders, messages, media, depending on the strategy. Entities follow the `entity` JSON
Schema; see the [machine interface](../reference/machine-interface.md) and
[the capture package](../concepts/capture-package.md). When
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) rebuilt the entities of the
capture, the `jsonl`, `csv` and `html` exports take the rebuilt ones; `bagit` packs the capture
as it was made.

## CSV

```bash
maruvan export example-news --format csv -o example-news.csv
```

One row per entity, UTF-8 without BOM, quoting by RFC 4180. Nested objects are spread into
columns such as `author_name`, `file_path` and `raw_ref_artifact`. Lists and free-form
fields (`attachments`, `metrics`, `extra`) stay JSON strings; `null` is an empty cell.

## Static HTML view

```bash
maruvan export example-channel --format html -o example-channel-view
```

```bash
maruvan export example-channel --format html -o example-channel-view.zip
```

The view is a folder, or a ZIP with one top-level folder when `-o` ends in `.zip`. Open
its `index.html` in any browser. It holds:

- `index.html` — the project, the source, the strategy, the capture, dates, status, counts
  of entities by kind and a table of contents;
- feeds by kind (`messages-N.html`, `posts-N.html`, `comments-N.html`, `videos-N.html`) in
  date order and pages (`pages-N.html`) by title, 100 items per page, with authors, dates,
  links to the original, attachments, replies and threads;
- `files-N.html` — every file and media item with size, type, date and sha256;
- `other-N.html` — channels, folders, accounts and other entities;
- `data/…` — copies of the files the entities point to, at the same paths as in the
  package. `--no-files` leaves them out, for large file storages;
- `maruvan-view.json` — what the view contains.

The view runs no scripts and loads nothing from other hosts: styles are inline and a
Content Security Policy forbids scripts and remote loads. Secrets in URLs are masked. An
existing folder is replaced only if it is an earlier view.

The view works best for feeds, mail, wikis and file storages. For a web capture it lists
the saved pages; the site itself opens from the WACZ export.

## Personal data warning

`maruvan export` warns that a capture may contain personal data of other people when its
project lists credentials, or when the capture is an import of a personal archive
(`import.mail`, `import.google.takeout`, `import.telegram_desktop` of a chat that is not public, and `import.wparc` of a dump that was made with a login). The warning goes to stderr before every export,
into `warnings` of the `--json` result and onto the first page of the HTML view. Check the
data before you share the file. See [logins](logins-and-certificates.md).

## For scripts

With `--json`, the command prints the path, the format, the size in bytes, the capture
folder and the warnings:

```bash
maruvan export example-news --format wacz --json
```

The Ruarxive profile of BagIt from the specification is not built yet.

## Cite a capture

To refer to a capture in a paper, a report or a court filing, print its citation line:

```bash
maruvan cite example-news
maruvan cite example-news --format bibtex >> references.bib
```

The line names the source address, the capture date, the capture id and the SHA-256 of
`maruvan.json`. Whoever gets the package later can compare the checksum and run
`maruvan verify` to check every file. `--format csl-json` gives an array for Zotero or
Pandoc. `maruvan cite --collection NAME` cites every project of a collection, such as the
[sources of a text](automation-and-agents.md#save-the-sources-of-a-text). See
[`maruvan cite`](../reference/cli.md#maruvan-cite).

## Related

- [The capture package](../concepts/capture-package.md)
- [`maruvan export`](../reference/cli.md#maruvan-export)
- [`maruvan cite`](../reference/cli.md#maruvan-cite)
- [Automation and AI agents](automation-and-agents.md)
