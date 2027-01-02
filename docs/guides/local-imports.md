# Local imports: Google Takeout, mail, web archives, mirrors, Telegram, wparc and ydiskarc

[Русская версия](../ru/guides/local-imports.md)

Seven strategies read files you already have instead of a link:

- `import.google.takeout` imports a Google account export (Google Takeout).
- `import.mail` imports mailboxes: mbox, EML, Apple Mail EMLX, Maildir and PST.
- `import.warc` imports the web archives of other programs: WARC and WACZ files (new in 0.7).
- `import.mirror` imports websites that HTTrack or wget saved as files (new in 0.7).
- `import.telegram_desktop` imports chats that Telegram Desktop exported (new in 0.7).
- `import.wparc` and `import.ydiskarc` import what the tools wparc and ydiskarc saved without Maruvan (new in 0.7).

They send nothing over the network. They copy the data into a capture package with
checksums, keep proof of what the package was made from and build entities for each file,
message or page. All are resumable: an interrupted import continues where it stopped and does
not copy saved files again.

## Project files with `target.path`

A local import names a file or a folder in `target.path` instead of `target.url`. This
field needs project format 1.1 ([ADR-0020](../adr/0020-local-import-target.md)):

- write `maruvan: "1.1"` at the top;
- a relative path is resolved against the folder of the project file, so the project
  folder can move to another machine together with the data; `~` is the home folder;
- `strategy.id` is required: local files are not detected, and `maruvan project new`
  takes only links. Write the project file by hand, or let `maruvan import` write it for a
  [web archive](#web-archives-importwarc), a [mirror of a website](#mirrors-of-httrack-and-wget-importmirror),
  a [Telegram chat](#telegram-importtelegram_desktop) or the
  [output of wparc and ydiskarc](#output-of-wparc-and-ydiskarc-importwparc-importydiskarc).

Check the file before the first run:

```bash
maruvan project validate project.yaml
```

`maruvan run project.yaml --dry-run` reads the source and prints an estimate without
writing a package.

See [project file: `target`](../reference/project-file.md#target).

## Google Takeout: `import.google.takeout`

The source is one archive, any part of a multi-part export, the folder with the parts, or
an unpacked export. Takeout splits a big export into `takeout-<time>-001.zip`, `-002.zip`
and so on: point at one part or at their folder and all parts are read. ZIP and TGZ
archives are supported. Paths inside archives are checked, so nothing leaves the package.

```yaml
maruvan: "1.1"
kind: project
name: my-google-2026
title: My Google account, December 2026
description: "Takeout export of my Google account: Photos, Drive and Keep."
target:
  path: takeout/            # next to project.yaml
strategy:
  id: import.google.takeout
  options:
    services: [photos, drive, keep]
    exclude: ["Google Photos/Trash/*"]
```

Options that matter:

- `services`: services to import. Known names: `photos`, `drive`, `mail`, `youtube`,
  `blogger`, `calendar`, `contacts`, `keep`, `chrome`, `maps`, `location`, `fit`, `tasks`.
  Folders are recognized by their English or Russian names; unknown folders are named by a
  slug of their name. Empty imports all.
- `exclude`: glob patterns for paths inside `Takeout/`.
- `photos_metadata` (on by default): the JSON next to each photo or video — time taken,
  place, people, description — goes into the media entity.
- `hash_archives` (on by default): the sha256 of each archive goes into the manifest. A
  large export then takes one more read of every archive.

What you get:

```
data/
├── files/<service folder>/…     every file of the export with sha256, by its folder inside
│                                Takeout/ (such as files/Google Photos/…), without the
│                                Takeout/ prefix
├── raw/takeout/files.jsonl      the archive and the original path of each file
├── logs/skipped.tsv             skipped files and why: services, exclude, unsafe path
└── normalized/entities.jsonl.gz file and media entities
```

The source archives are not copied: the manifest lists each one with its size and sha256,
so the package proves what it was made from.

Options: [reference](../reference/strategies.md#importgoogletakeout).

## Mail: `import.mail`

The source is a file or a folder with mail: a Thunderbird profile, a Maildir, an Apple Mail
folder, a Pipermail archive, single `.eml` files or a PST file. Files are recognized by
their content, not their names; gzip files are opened transparently (Pipermail archives are
`*.txt.gz`). Folder names come from the paths: Thunderbird subfolders in `<name>.sbd/`,
Maildir++ folders such as `.Parent.Child`.

```yaml
maruvan: "1.1"
kind: project
name: old-mail
title: Old mailboxes
description: Thunderbird mailboxes of 2010–2020, without spam and trash.
target:
  path: ~/mail-archive/thunderbird-profile/Mail/
strategy:
  id: import.mail
  options:
    folders: ["Inbox", "Archive/*"]
    exclude: ["Trash*", "*/Junk"]
    extract_attachments: true
```

Options that matter:

- `folders`: mail folders to import, as glob patterns; a pattern takes the subfolders too.
  Empty imports all.
- `exclude`: glob patterns for file paths inside the source folder.
- `keep_source` (on by default): keep mbox and PST files whole in `source/` besides the
  EML of each message. Turning it off halves the size of the package; the sha256 of the
  source files stays in the manifest.
- `extract_attachments`: save attachments as separate files next to each message, with
  file entities. They stay inside the EML in any case.

### PST and OST files

PST and OST files are converted by `readpst` from libpst. Maruvan looks for it in the
[managed tools folder](../reference/storage-and-environment.md#tools-folder), then on `PATH`.
`readpst` is GPL software, so Maruvan runs it as a separate program and never bundles or
installs it. Install it with one of:

```bash
brew install libpst
```

```bash
apt install pst-utils
```

```bash
dnf install libpst
```

Or convert the file to mbox yourself. Check that Maruvan finds it:

```bash
maruvan tools status readpst
```

`readpst` is an optional tool of `import.mail`: mbox, EML, EMLX and Maildir need nothing
else. Without `readpst`, a source of only PST files stops the run with exit code 4 and
these instructions. In a folder with other mail, PST files are skipped with a warning and
listed in `logs/skipped.tsv`, and the capture is partial (exit code 3).

What you get:

```
data/
├── mail/<folder>/000001.eml     each message as it was, one EML file per message
├── mail/<folder>/000001/…       its attachments, with extract_attachments: true
├── source/…                     mbox and PST files whole, with keep_source: true
├── raw/mail/*.jsonl             where each folder and message was in the source
└── normalized/entities.jsonl.gz message entities: sender, recipients, subject, date,
                                 text, thread and the list of attachments
```

Options: [reference](../reference/strategies.md#importmail).

## Web archives: `import.warc`

New in 0.7. wget, grab-site, Heritrix, Browsertrix, ArchiveWeb.page and other programs write what they
save into WARC files, or into WACZ files, which have WARC files and a list of pages in them. One command
makes a project with a capture of such a file:

```bash
maruvan import old-site.wacz
```

It takes `.warc`, `.warc.gz`, `.warc.xz` and `.wacz` files. A folder with them, at any depth, becomes one capture, because
programs such as grab-site split one crawl into many files:

```bash
maruvan import ~/crawls/example.org-2019/
```

In the [interface](interface.md#import-files) you can drop the files on the page instead.

Then the archive is like a site that Maruvan crawled itself: open it with `maruvan view`, find its pages with
`maruvan search`, export it, cite it, keep it checked.

The project gets its name from the file, and its title and address from the archive when it has them. To set something
yourself, write the project file by hand, or change the one that the command made and run `maruvan run NAME`:

```yaml
maruvan: "1.1"
kind: project
name: example-2019
title: Example.org before the redesign
description: "The crawl of example.org with grab-site, May 2019."
target:
  path: ~/crawls/example.org-2019/
  url: https://example.org/
strategy:
  id: import.warc
```

What happens with the files:

- **The records are not changed.** A file is copied as it is. Only a file that is not compressed, or is compressed as a
  whole, is compressed again, each record on its own: a viewer could not open a page from it otherwise. Its unpacked
  content stays the same to the byte. `raw/warc/files.jsonl` has the SHA-256 of the file you gave.
  A `.warc.xz` file is always packed again in this way, so its copy in the capture is larger.
- **The index is made from the records**, and not taken from the WACZ. The checksums in the archive are
  compared. When one is wrong, the file is kept, and the run ends with exit code 5.
- **A damaged file is read to its end**, over the damaged places. The capture is `partial` then, and
  `logs/damaged.tsv` names the places.
- **Pages** come from the list of the WACZ, with the title and the text that the browser showed. A WARC file has no such
  list: every HTML page that was answered without an error is a page. Some programs list only a few pages of a
  WACZ. The command says how many others there are, and the option `detect_pages: true` adds them.
- A page or a document that was recorded several times is found in the search as it was last. The earlier ones are in
  the capture too: the replay opens them by their date.

`maruvan cite` says when the pages were recorded, and not only when you imported them.

```
data/
├── web/archive/…                the WARC files
├── web/indexes/, web/pages/     the index and the list of pages, made by Maruvan
├── raw/warc/files.jsonl         where each WARC file came from, its size and its sha256
├── raw/warc/<name>.wacz/…       what else the WACZ had: description, signature, lists, logs
├── logs/damaged.tsv             damaged places, wrong checksums and files that are not read
└── normalized/entities.jsonl.gz page and file entities
```

> [!WARNING]
> Other programs record the cookies and passwords of the browser. Maruvan keeps the records as they are, so these stay in
> the capture. The command says how many requests have them. Look at such an archive before you
> give it or its export to somebody.

Not read: ARC files and `.warc.zst` files. In a folder they make the capture `partial`; convert them to `.warc.gz` first, for
example with `warcio recompress` for ARC. A page that was saved with the compression `br` or `zstd` opens in the replay, but
has no text for the search unless the list of the WACZ has it.

Options: [reference](../reference/strategies.md#importwarc).

## Mirrors of HTTrack and wget: `import.mirror`

New in 0.7. HTTrack and `wget --mirror` save a website as a folder with files that a browser opens from the disk. For a site that is
gone, such a folder is often the only copy. One command makes a project with a capture of it:

```bash
maruvan import ~/mirrors/example.org
```

The folder is the whole mirror, and not one of the folders in it: for HTTrack the one that has `hts-cache/` and `hts-log.txt`, for wget the one
where the folders with the names of the sites are. A folder that has several mirrors of HTTrack gives a project for each. A mirror in
an archive has to be unpacked first.

A mirror of wget has no sign of its own. The command takes a folder for one when all folders in it are named as sites and there are
pages in them, or when it is itself named as a site and has pages. When there are WARC files beside them (`wget --warc-file`), it [imports these](#web-archives-importwarc) instead, because they have the
answers of the server too.

### A project file

Write it by hand for a folder that the command does not know, such as a part of a mirror:

```yaml
maruvan: "1.1"
kind: project
name: example-2012
title: Example.org in 2012
description: "The site as I saved it with wget in 2012."
target:
  path: ~/mirrors/old-site/
  url: https://example.org/
strategy:
  id: import.mirror
```

`target.url` is needed only when neither HTTrack nor the names of the folders say which site it is. Its `https` counts for the
files of this site: the names of files do not have it.

### The addresses of the files

`raw/mirror/files.jsonl` has the address of each file and, in `address_from`, what it comes from:

| `address_from` | Where the address is from | How sure it is |
|---|---|---|
| `cache` | `hts-cache/` of HTTrack, which lists every address that it asked for | The address itself |
| `page` | the comment that HTTrack writes into a page | The address itself, often without `https` |
| `path` | the folder and the name of the file | A guess: `about.html` may have been `/about` |

### What is in the capture

```
data/
├── files/…                       the files, in the folders of the mirror
├── raw/mirror/files.jsonl        every file: its path in the mirror, address, type, size and sha256
├── raw/mirror/mirror.json        the folder, the version of HTTrack, what was left out
├── raw/mirror/new.zip            the cache of HTTrack: the pages as the site sent them
└── normalized/entities.jsonl.gz  page and file entities
```

- **Pages and documents** are found by `maruvan search`, as those of a crawled site. Pages that HTTrack wrote itself, answers with an
  error and the `.orig` files of wget are kept as files only.
- **It is no web archive.** `maruvan view` shows a list of pages with their text and their files, and no replay of the site. HTTrack
  changed the links in the pages, so that they lead to files. A name that is not safe on every system, such as
  `index.html?p=2`, is changed in the capture, and links to it do not open there. Keep the mirror itself for reading.
- **Not copied:** `cookies.txt`, the logs with the command line, which may have a password, and the rest of the cache.
  `mirror.json` has their names.
- **Gaps are told.** The command says which addresses HTTrack could not save, which files are gone from the folder, and whether
  HTTrack was stopped before the end. The capture is complete all the same, because it has all that the folder has.

Options: none, see the [reference](../reference/strategies.md#importmirror).

## Telegram: `import.telegram_desktop`

New in 0.7. Telegram Desktop can export one chat ("Export chat history" in the menu of the chat) or a whole account
(Settings → Advanced → Export Telegram data). For a channel that was closed, or a chat that you left, such a
folder is often the only copy. Choose the format **Machine-readable JSON** there: an export that has only HTML is not read.

One command makes a project with a capture of an exported chat:

```bash
maruvan import "~/Downloads/Telegram Desktop/ChatExport_2026-12-30"
```

A ZIP file with the folder is taken as well, without unpacking it first: `maruvan import ChatExport_2026-12-30.zip`.

Then the chat is like a channel that Maruvan saved itself: open it with `maruvan view` or in the interface, find its
messages with `maruvan search`, export it, keep it checked.

### The export of an account

Every chat becomes a project of its own. Without a choice the command imports nothing and lists the chats:

```bash
maruvan import ~/Downloads/DataExport_2026-12-30
```

Name those you want by number or by exact name, or take all of them, which may be hundreds of projects:

```bash
maruvan import ~/Downloads/DataExport_2026-12-30 --chat 1234567890 --chat "Open data"
```

```bash
maruvan import ~/Downloads/DataExport_2026-12-30 --all-chats
```

Only the chosen chat goes into a capture. Contacts, sessions with their IP addresses, stories and profile pictures of the
account are not imported.

### A project file

```yaml
maruvan: "1.1"
kind: project
name: open-data-channel
title: Open data channel
description: "My export of the channel, made before it was closed."
target:
  path: ~/Downloads/ChatExport_2026-12-30/
  url: https://t.me/opendata
strategy:
  id: import.telegram_desktop
```

- `target.url` is optional. An export does not have the public name of a channel. With it here the messages get their
  addresses, and the history of the project compares the export with what
  [the other Telegram strategies](telegram.md) saved of the channel. The channel itself is listed as changed then,
  because an export does not have its description.
- `chat`: the number or the exact name of the chat in the export of an account.
- `timezone`: see below.

To import a newer export of the same chat, write its path into the project file and run `maruvan run NAME`. The history shows
what is new and what was edited. It never says that a message was deleted: an export may have only a period, and does not say so.

### What is in the capture, and what is not

An export has less than Telegram itself: no views, no comments of a channel, no sign that several photos are one album.

**Files.** By default Telegram Desktop exports only photos up to 8 MB. In the place of any other file it writes why it
left it out. The capture is complete all the same, because it has all that the export has; the command says how many files these
are. To have them, export the chat again with all kinds of files and a higher size limit. A file that a message
names and the folder does not have makes the capture `partial`.

**Times.** Exports of Telegram Desktop before version 4.0 (June 2022) have only the local time of the computer that made them. They
are read as times of your computer, and the command says so. If that was another time zone, set `timezone: Europe/Moscow`
or `timezone: "+03:00"` in the options.

**Damage.** An export that was interrupted, or has damaged places, is read over them. The capture is `partial` then.

```
data/
├── raw/telegram_desktop/result.json   the chat, byte for byte as Telegram Desktop wrote it
├── raw/telegram_desktop/files.jsonl   every file that a message names: where it is, or why it is not there
├── raw/telegram_desktop/import.json   the source, its size and sha256, the chat, the time zone
├── files/…                            photos, videos, documents and the rest, by their paths in the export
└── normalized/entities.jsonl.gz       channel, account, message and media entities
```

> [!WARNING]
> A chat is the words of other people, and a shared contact has a phone number, which stays in `result.json`. `maruvan export` warns
> about a capture of a chat that is not public. Look at it before you give it to somebody.

Options: [reference](../reference/strategies.md#importtelegram_desktop).

## Output of wparc and ydiskarc: `import.wparc`, `import.ydiskarc`

New in 0.7. [wparc](https://github.com/ruarxive/wparc) saves WordPress sites through their REST API, and
[ydiskarc](https://github.com/ruarxive/ydiskarc) saves public folders of Yandex Disk. Maruvan runs both
itself for [WordPress](websites.md) and [Yandex Disk](files-and-storage.md). When you ran them on your own, and the
site or the folder is perhaps gone, import the folder that they wrote:

```bash
maruvan import ~/archive/blog.example.org
```

A folder with several such outputs side by side gives a project for each:

```bash
maruvan import ~/archive
```

Neither the network nor the tools are needed. The captures have the same entities as those of `cms.wordpress.api` and
`cloud.yandex_disk.public`, so the viewer and the search work as with them.

### A project file

```yaml
maruvan: "1.1"
kind: project
name: blog-2022
title: Example blog
description: "The blog as wparc saved it in 2022."
target:
  path: ~/archive/blog.example.org/
  url: https://blog.example.org/
strategy:
  id: import.wparc
```

`target.url` is needed only when the output does not say where it is from. wparc saves the address in `data/wp-json.json`, and
ydiskarc the link in `_metadata.json`. For Yandex Disk, a `target.url` in the project counts before the saved one.

When the site or the folder is still there, one project can have both: import the old output first, then remove `path` from
`target`, set the strategy to `cms.wordpress.api` or `cloud.yandex_disk.public`, and run the project again. The history shows what is new
and what has changed since the output was made. It does not say what was deleted: a strategy tells that only of what it
saw itself. For Yandex Disk, write the link of the folder into `target.url` before the import, and do not change it.

Do not import an old output into a project that has newer captures. Its history goes by the time of the captures, so old texts would look
like a new change.

### What makes a capture partial

Both tools are quiet about what they could not save. The import compares the files with the lists, and the capture is
`partial` (exit code 3) when something is not there:

| Output | What is missing |
|---|---|
| wparc | posts, pages, comments or another main list that the site has and the folder does not: wparc was stopped, or the site refused it |
| wparc | a media file of the list; an error page in the place of a picture, which wparc of 2022 saved too |
| ydiskarc | a file of the list |
| ydiskarc | items of a folder with more than 1000: ydiskarc reads only the first 1000 |
| ydiskarc | the list of a folder (`_metadata.json`), or it is damaged. The files that are there are saved |

`logs/skipped.tsv` names each file. An output without any files is complete, because nobody asked for them: `wparc dump` without
`wparc getfiles`, or `ydiskarc sync --nofiles`. The command says so.

ydiskarc does not compare checksums, and Maruvan does: when a file is not the one that Yandex Disk listed, for example
because the download was cut, it is saved and the run ends with exit code 5.

### What is in the capture

```
data/
├── raw/wparc/<host>/data/…        the files of data/, as wparc wrote them
├── raw/ydiskarc/…/_metadata.json  the answers of Yandex Disk, as ydiskarc saved them
├── raw/yadisk/inventory.jsonl     every file of Yandex Disk: its checksums and where it is
├── files/…                        media and files, by their paths at the source
├── logs/skipped.tsv               what the lists have and the output does not
└── normalized/entities.jsonl.gz   the entities
```

- Files that no list names are saved too: the list may have changed between two runs of a tool. Only when the link
  was to one file of Yandex Disk, other files in the folder are not imported, and the command says so.
- `index.sqlite3` and `dump.warc.gz` of wparc are not copied: wparc makes them from `data/`. Hidden files are not copied
  either, so the API key in `.ydiskarc` never gets into a capture.
- `ydiskarc full` saves a folder as one ZIP file. It stays one file: its content is not listed.
- The output does not say when it was made. The field `files_written` of the coverage has the times of its files on
  your disk, which a copy may have changed.

> [!WARNING]
> wparc can run with a login. Then the records have drafts and the emails of authors, which stay in `raw/wparc/`. The import says how many
> such records there are, and `maruvan export` warns about the capture.

Options: none, see the reference of [`import.wparc`](../reference/strategies.md#importwparc) and
[`import.ydiskarc`](../reference/strategies.md#importydiskarc).

## Limits

- Imports read local files only. Downloading an export from the account itself is not
  built.
- Other account exports (Facebook, VK and more) are described in the
  [strategy catalog](../03-strategies.md) (in Russian) and are not built, see the [roadmap](../roadmap.md).
- An account export holds personal data of other people: correspondents, people in photos.
  Check a package before you share it.

## Related

- [Interrupted and large captures](large-captures.md)
- [The capture package](../concepts/capture-package.md)
- [ADR-0020: local import target](../adr/0020-local-import-target.md) (in Russian)
- [ADR-0059: web archives](../adr/0059-web-archive-import.md) (in Russian)
- [ADR-0060: Telegram Desktop](../adr/0060-telegram-desktop-import.md) (in Russian)
- [ADR-0061: output of wparc and ydiskarc](../adr/0061-tool-output-import.md) (in Russian)
- [ADR-0065: mirrors of HTTrack and wget](../adr/0065-mirror-import.md) (in Russian)
- [Strategy catalog, sections 1.14 and 1.15](../03-strategies.md) (in Russian)
