# Local imports: Google Takeout, mail and web archives

[Русская версия](../ru/guides/local-imports.md)

Three strategies read files you already have instead of a link:

- `import.google.takeout` imports a Google account export (Google Takeout).
- `import.mail` imports mailboxes: mbox, EML, Apple Mail EMLX, Maildir and PST.
- `import.warc` imports the web archives of other programs: WARC and WACZ files (new in 0.7).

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
  [web archive](#web-archives-importwarc).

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

It takes `.warc`, `.warc.gz` and `.wacz` files. A folder with them, at any depth, becomes one capture, because
programs such as grab-site split one crawl into many files:

```bash
maruvan import ~/crawls/example.org-2019/
```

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

## Limits

- Imports read local files only. Downloading an export from the account itself is not
  built.
- Other account exports (Facebook, VK, Telegram Desktop and more) are described in the
  [strategy catalog](../03-strategies.md) (in Russian); the import of Telegram Desktop
  exports is **Planned (0.7)**, see the [roadmap](../roadmap.md).
- An account export holds personal data of other people: correspondents, people in photos.
  Check a package before you share it.

## Related

- [Interrupted and large captures](large-captures.md)
- [The capture package](../concepts/capture-package.md)
- [ADR-0020: local import target](../adr/0020-local-import-target.md) (in Russian)
- [ADR-0059: web archives](../adr/0059-web-archive-import.md) (in Russian)
- [Strategy catalog, sections 1.14 and 1.15](../03-strategies.md) (in Russian)
