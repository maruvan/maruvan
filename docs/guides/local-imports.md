# Local imports: Google Takeout and mail

[Русская версия](../ru/guides/local-imports.md)

Two strategies read files you already have instead of a link:

- `import.google.takeout` imports a Google account export (Google Takeout).
- `import.mail` imports mailboxes: mbox, EML, Apple Mail EMLX, Maildir and PST.

Both send nothing over the network. They copy the data into a capture package with
checksums, keep proof of what the package was made from and build entities for each file
or message. Both are resumable: an interrupted import continues where it stopped and does
not copy saved files again.

## Project files with `target.path`

A local import names a file or a folder in `target.path` instead of `target.url`. This
field needs project format 1.1 ([ADR-0020](../adr/0020-local-import-target.md)):

- write `maruvan: "1.1"` at the top;
- a relative path is resolved against the folder of the project file, so the project
  folder can move to another machine together with the data; `~` is the home folder;
- `strategy.id` is required: local files are not detected, and `maruvan project new`
  takes only links. Write the project file by hand.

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

## Limits

- Imports read local files only. Downloading an export from the account itself is not
  built.
- Other account exports (Facebook, VK, Telegram Desktop and more) are described in the
  [strategy catalog](../03-strategies.md) (in Russian); the import of Telegram Desktop
  exports is **Planned (0.6)**, see the [roadmap](../roadmap.md).
- An account export holds personal data of other people: correspondents, people in photos.
  Check a package before you share it.

## Related

- [Interrupted and large captures](large-captures.md)
- [The capture package](../concepts/capture-package.md)
- [ADR-0020: local import target](../adr/0020-local-import-target.md) (in Russian)
- [Strategy catalog, sections 1.14 and 1.15](../03-strategies.md) (in Russian)
