# Storage and environment

[Русская версия](../ru/reference/storage-and-environment.md)

Where Maruvan keeps projects, captures and credentials, and the environment variables it
reads.

## Storage root

Every registered project and its captures live under one storage root:

| OS | Default storage root |
|---|---|
| macOS | `~/Library/Application Support/maruvan/storage` |
| Linux | `~/.local/share/maruvan/storage` (or `$XDG_DATA_HOME/maruvan/storage`) |
| Windows | `%LOCALAPPDATA%\maruvan\storage` |

To use another folder, for example on an external disk, choose it once with
[`maruvan storage use DIR`](cli.md#maruvan-storage-use) (since 0.2). The
first capture in a terminal asks for the folder too. A command takes the first of these:

1. `--storage DIR`;
2. the environment variable `MARUVAN_STORAGE`;
3. `storage:` in the settings file;
4. the default folder of the table above.

`maruvan storage show` tells which folder is in use and why. `maruvan run` prints the
project folder and the capture folder when it starts.

### The settings file

| OS | Settings file |
|---|---|
| macOS, Linux | `~/.config/maruvan/config.yaml` (or `$XDG_CONFIG_HOME/maruvan/config.yaml`) |
| Windows | `%APPDATA%\maruvan\config.yaml` |

```yaml
storage: /Volumes/Archive/maruvan
bandwidth: 5MB
language: en
theme: dark
```

| Setting | Meaning |
|---|---|
| `storage` | The root of the storage; the path is absolute or starts with `~` |
| `bandwidth` | How much all captures of this computer may download in a second together, such as `5MB` or `20Mbit`; `0` or nothing is no limit ([guide](../guides/large-captures.md#leave-some-of-the-line-free)). Since 0.7 |
| `language` | Language of [the interface](../guides/interface.md): `en` or `ru`, and `hy`, `fr` or `de` (since 0.4); without it, that of the computer. Since 0.3 |
| `theme` | Theme of the interface: `system` (the default), `light` or `dark`. Since 0.3 |

The interface writes `language` and `theme` itself when you choose them there. A file with an
unknown setting, a relative path, a wrong value of `bandwidth` or broken YAML stops the command with exit code 2, so a typo
never sends captures to another folder. The file holds no secrets. A command with `--storage` needs only `bandwidth` of it: when
the file cannot be read, the command runs, and a warning says that no limit holds.

The folder `templates` beside the settings file has your own [templates of projects](project-file.md#templates)
(since 0.5).

### Moving the storage

[`maruvan storage move DIR`](cli.md#maruvan-storage-move) moves the storage to another
folder or disk, checks the copy and changes the setting. Do not move the folder by hand
while something runs in it. A folder moved by hand works after `maruvan storage use DIR`.

### When the storage is not there

An external disk may be disconnected, or be connected later than the scheduled run starts.

- The storage of the setting must be there: when its folder is missing or is an empty mount
  point, commands stop with exit code 8 and create nothing. Connect the disk, or choose
  another folder with `maruvan storage use DIR`. For a new folder given with `--storage` or
  `MARUVAN_STORAGE` this check is off: the first capture makes the folder, as before. For an
  external disk prefer the setting.
- When the disk goes away during a capture, the capture stops with exit code 8. On the
  disk stays what was saved until then. Run the same command again: a resumable strategy
  goes on, others start over.
- [`maruvan worker`](cli.md#maruvan-worker) waits for the disk and then goes on with its
  jobs. The tools of the [MCP server](mcp.md#tools) answer with exit code 8 until it is back.

Eject the disk rather than pull it out: the system then writes everything to it first. On
macOS and Linux pulling it out may also kill a running capture before it prints a reason.

A disk formatted as ExFAT or FAT keeps no file permissions, so the files of its packages are
not read-only. macOS puts a file `._NAME` beside each file there; Maruvan leaves these out of
packages and exports, and `maruvan verify` does not count them.

### Long paths on Windows

Windows opens a file only when its path has up to 259 characters, unless long paths are turned
on. The WARC files of a website have the longest paths that Maruvan makes by itself: the folder
of the storage, the name of the project and 180 characters more. So the first two may have 79
characters together.

When the path is too long, the capture stops before its first request with exit code 1, and the
message says how long the path is (since 0.6; before, the capture of a website was empty and
`complete`).

A file that Maruvan downloads keeps its name and its folders, up to 200 bytes for each name. So its
path can be too long although the path of the WARC file is not. A folder may have only 247
characters. The capture then stops at this file with exit code 1 and names it. The partial capture is
kept: once the path fits or long paths are turned on, the same command continues it.

Do one of these:

- choose a storage with a short path, such as `D:\maruvan`: `maruvan storage move DIR`, or
  `--storage DIR` for one run;
- turn on long paths: the group policy *Enable Win32 long paths*, or the value
  `LongPathsEnabled` = `1` in the registry key
  `HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\FileSystem`
  ([Microsoft](https://learn.microsoft.com/windows/win32/fileio/maximum-file-path-limitation),
  Windows 10 version 1607 and later). Then restart the computer. Maruvan has no setting of its
  own for this. Other programs may still not open such files.

## Layout

```text
<storage-root>/
├── maruvan-storage.json                   marks the folder as a storage
├── maruvan.db                             catalog: projects, captures, jobs (SQLite)
├── backups/                               daily copies of the catalog, the last 7
├── search/                                search index, built again when deleted
├── normalized/                            entities rebuilt by `maruvan normalize`
├── history/                               what changed between captures, built again when deleted
├── trash/                                 deleted captures and projects, until emptied
└── collections/
    └── <collection>/                      default: "default"
        ├── renamed.json                   former names of renamed projects
        └── projects/
            └── <project-name>/
                ├── project.yaml           stored copy of the project file, with its id
                ├── .maruvan-sync.json     checksum of the external file at the last run
                ├── .maruvan-schedule.json present while the schedule is paused
                ├── .lock                  present while a run is active
                └── captures/
                    ├── 20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4/            finished
                    └── 20261204T090000Z-cap_01M8YA2B3C4D5E6F7G8H9J0KMN.partial/    running or interrupted
```

- A **collection** groups projects; it comes from the `collection` field of the project
  file.
- A **project folder** is named after the project's `name`.
- A **capture folder** is named `<UTC start time>-<capture id>`. While the capture runs or
  after it was interrupted, the name ends with `.partial`; the folder holds
  `maruvan-resume.json` and the strategy's working state in `.tmp/`. When the capture ends,
  the folder is finalized and renamed atomically. An interrupted capture that cannot be
  resumed (another address, other options, apart from the ones the strategy declares adjustable, or
  `--fresh`) is renamed to `.abandoned` and kept.
- Only one run of a project can be active at a time. A second run exits with code 6. If a
  run died and left `.lock` behind, Maruvan removes the stale lock when the process that
  held it is gone.

The content of a finished capture is described in
[The capture package](../concepts/capture-package.md).

`search/` holds the index of [`maruvan search`](cli.md#maruvan-search) (since 0.2):
`index.sqlite`, a SQLite database with full-text search. It is made from the
captures, so deleting it loses nothing; the next search builds it again. Each search adds
captures finished since the last one and drops deleted ones; while `maruvan serve` runs, it does
this after every capture (since 0.4). The index also has the text of saved
[documents](cli.md#text-of-documents) (since 0.4), so it grows with them: 60 books of 600 pages take
about 150 MB. A new release may change the format of the index: the first
search after the update then builds it once more. A damaged index is built again too, as is one whose full-text table this SQLite cannot open (made by a newer
SQLite), and [`maruvan reindex`](cli.md#maruvan-reindex) builds it again on request. When the storage cannot be written (an archive on a read-only disk or share),
an index already in it still serves searches as it is; once it would have to change, or
when there is none, the index lives in the user cache instead: `search/<key>/index.sqlite`
under the cache folder of Maruvan (`~/Library/Caches/maruvan` on macOS, `~/.cache/maruvan`
on Linux, `%LOCALAPPDATA%\maruvan\Cache` on Windows), with a key made from the storage
path. Maruvan learns this from SQLite's own errors rather than from the permissions a
share reports. While that copy exists, searches use it; once SQLite can change the index in
the storage again (Maruvan begins a change and rolls it back, writing nothing), the storage
takes over and the copy is removed. The cache folder can be deleted at any time.

The same cache folder holds `pacing.sqlite`, the turns of requests to each host that all
Maruvan processes of the computer share (FR-NET-15): a capture waits for the turn of a host
another capture has taken, so the rate of `network.per_host_rps` holds however many
captures run at the same time. The file is small and can be deleted while nothing runs.
`MARUVAN_PACING_FILE` names another file, for example one on a disk shared by the
machines that capture the same sites. When the file cannot be used, Maruvan warns and
each process paces its requests by itself. The [bandwidth limit](../guides/large-captures.md#leave-some-of-the-line-free)
is shared through the same file (since 0.7).

`maruvan.db` is the catalog of the storage (since 0.2,
[ADR-0032](../adr/0032-catalog-and-jobs.md), in Russian): a SQLite database in WAL mode,
with `maruvan.db-wal` and `maruvan.db-shm` beside it while it is open. It lists the
projects and captures, made from the folders, and keeps the jobs: every registered
`maruvan run`, with its state and events (see [`maruvan jobs`](cli.md#maruvan-jobs-list)),
the last [integrity check](cli.md#maruvan-verify) of each capture, when each
[schedule](cli.md#maruvan-schedule-list) runs next and the
[notifications](cli.md#maruvan-notifications-list) (since 0.5), and the
[annotations](cli.md#maruvan-annotations-add).
The projects and captures are built again by [`maruvan reindex`](cli.md#maruvan-reindex);
the jobs, checks, notifications and annotations are not in the folders, so deleting the file loses
them, and nothing else. The schedules are in the project files and count from the last capture then. When the storage cannot be written, the catalog lives in the user cache, as the search
index does: `catalog/<key>/maruvan.db` under the cache folder of Maruvan. A catalog made
by a newer Maruvan is not opened: commands that need it exit with code 8, and a run warns
and captures without recording its job.

`backups/` holds copies of the catalog, for the history of jobs and the annotations
(NFR-REL-02). The first command of a day (UTC) that opens a catalog with either copies it to
`maruvan-YYYYMMDD.db`, also while other processes use it; the 7 newest copies stay, and
files with other names are left alone. A copy that fails the integrity check of SQLite is
not kept, and Maruvan warns: the catalog is damaged then, and the older copies stay. A
backup that cannot be made only gives a warning.

A catalog that is found damaged when it is opened is moved to
`maruvan.db.damaged-<time>`, and the newest good backup takes its place. Jobs and
annotations recorded after that backup are lost, and jobs that were queued or running in it
become `interrupted`, so a worker does not run them a second time: queue again the ones you
still need. Without a good backup the catalog starts empty. Either way, `maruvan reindex`
lists the projects and captures again.

To go back to a backup yourself, stop every Maruvan process that uses the storage, move
`maruvan.db`, `maruvan.db-wal` and `maruvan.db-shm` away, and copy the backup to
`maruvan.db`. Jobs that were queued in it are queued again: look at
`maruvan jobs list --state queued` before you start a worker.

`normalized/` holds the entities that [`maruvan normalize`](cli.md#maruvan-normalize) built
again (since 0.2, [ADR-0036](../adr/0036-normalizers.md), in Russian), in a
folder `<capture id>/` with `entities.jsonl.gz` and `maruvan-normalized.json`, which names the
normalizer, the version of Maruvan and how many entities of each kind there are. Only captures whose entities differ from those of
their package have one. Deleting it loses nothing: the entities of the package count again,
and the command can rebuild the others. `maruvan trash empty` deletes it with its capture.

### Files that captures share

A full capture of a folder that has hardly changed takes hardly any new space (since 0.5,
[ADR-0053](../adr/0053-shared-files.md), in Russian). A file that an earlier capture of the project
has too shares its space on the disk with it:

| File system | What Maruvan does |
|---|---|
| APFS, Btrfs, XFS with reflinks | A clone: a file of its own with the same blocks |
| HFS+, ext4, NTFS | A hard link: one file in both packages |
| ExFAT, FAT, some network shares | A copy |

- Every capture is still whole: it has all its files, `maruvan verify` checks them, and deleting one
  capture changes nothing in another.
- Both files are compared byte by byte first, so a damaged one is not passed on.
- With the default [`payload_policy`](../guides/files-and-storage.md#where-file-bodies-go) such a file
  is not written into WARC a second time either.
- Deleting a capture frees less than its size: what another capture has too stays. The sizes that the
  commands show are those of the packages; [`maruvan storage usage`](cli.md#maruvan-storage-usage) shows the space on the
  disk (since 0.7).
- A program that copies the storage without looking at links or clones makes whole files again. To
  move it to another disk, use [`maruvan storage move`](cli.md#maruvan-storage-move).
- There is one copy on the disk, and a failing disk damages it in every capture. Keep a copy of the
  storage on another disk.

What is only in WARC, such as the pages of a website, is not shared: for these, save
[only what changed](../guides/websites.md#only-what-changed). Captures made before 0.5 do not share files with each other.
`MARUVAN_SHARE_FILES` turns the sharing off or rules out hard links.

### History of a project

`history/` holds one SQLite file per project, `<project id>.sqlite` (since 0.5,
[ADR-0049](../adr/0049-versions-and-deletions.md), in Russian): what is new, changed, deleted
and back in each capture. It is made from the packages, so deleting it loses nothing: the next
run of the project, or [`maruvan reindex`](cli.md#maruvan-reindex), builds it again. A million
messages need about 250 MB.

- **Changed** means that a reader would see a difference: in the title, the text, the
  attachments, the content or the name of a file. Views, reactions and parts of the HTML that
  nobody sees do not count.
- **Gone** means that the source answered that the object does not exist, or did not show it in
  a list that the capture read to its end, with the same strategy and the same credentials. An
  error, a limit, a closed access or a lost link does not prove it. A capture has to say
  [what it checked](../concepts/capture-package.md#what-a-capture-checked). So far the strategies
  for FTP, S3, Nextcloud, Yandex Disk, Google Drive, [wikis](../guides/wikis.md#save-the-wiki-again),
  [WordPress](../guides/websites.md#save-the-blog-again),
  [Telegram](../guides/telegram.md#save-the-channel-again) and
  [websites](../guides/websites.md#save-the-site-again) do this.
- **Missing** means that 20 objects or more, and more than half of the known ones, of all or of
  one kind, disappeared at once. A broken source looks like this, so the next capture confirms
  them or brings them back.

[`maruvan captures diff`](cli.md#maruvan-captures-diff) lists what differs between two captures,
[`maruvan captures state`](cli.md#maruvan-captures-state) what the project had at the time of one, and
[`maruvan captures history`](cli.md#maruvan-captures-history) when one object came, changed and went. The
counts of each capture are in the catalog too. When a capture is deleted, restored or
imported, or its entities are built again, the project is compared once more. When the storage
cannot be written, the history lives in the user cache: `history/<key>/` under the cache folder
of Maruvan.

### Other folders

`trash/` holds deleted captures and projects (since 0.2, FR-STO-09):
each in a folder `<deleted>-<id>/` with `maruvan-trash.json` and the moved folder as it was.
See [`maruvan trash list`](cli.md#maruvan-trash-list). Nothing leaves the trash until
`maruvan trash empty` after a confirmation. Captures that the
[rules of a project](project-file.md#keep) do not keep go there too (since 0.5).

While `maruvan import` runs, the package it copies and checks is in a folder `.import-…` of
the storage root. One that stays after the computer was turned off can be deleted.

Files that are [dropped on a page](../guides/interface.md#import-files) of `maruvan serve` are copied into a folder
`.upload-…` of the storage root (since 0.7). A web archive then waits in `.dropped/` in the folder of its project until a
capture is finished. Only Maruvan writes there, and it deletes what is there: keep your own files elsewhere.

`exports/` holds the exports made by the `export_capture` tool of the
[MCP server](mcp.md); `maruvan export` writes where `-o` says, or in the current folder.

## Writing outside the storage

`maruvan run project.yaml --no-register --output DIR` writes the package into `DIR` and does
not touch the storage. Use it for one-off captures or when another system manages the
files.

## Credentials folder

Browser profiles, client certificates and imported cookies are kept next to the storage, in
folders only your OS user can open (mode `0700`):

| OS | Default credentials folder |
|---|---|
| macOS | `~/Library/Application Support/maruvan/credentials` |
| Linux | `~/.local/share/maruvan/credentials` |
| Windows | `%LOCALAPPDATA%\maruvan\credentials` |

```text
credentials/
├── browser_profiles/<name>/     browser profile with a login (browser_profile:<name>)
├── client_certs/<name>/         PEM certificate and key (client_cert:<name>)
├── cookies/<name>/              cookies of a login and their sites (cookies:<name>)
├── telegram/<name>/             Telegram session and API keys (telegram:<name>)
├── app_passwords/<name>/        sites of an application password (app_password:<name>)
└── api_keys/<name>/             sites of an API key (api_key:<name>)
```

An application password, an API key and the passphrase of a certificate key are not in these
folders: `maruvan auth add` keeps them in the
[keyring of the system](../guides/logins-and-certificates.md#the-keyring-of-your-system),
under names such as `maruvan/app_password:blog` (since 0.2).

Manage them only with `maruvan auth`: see [Logins and client certificates](../guides/logins-and-certificates.md).

## Tools folder

External tools that strategies run as separate programs are looked up first in a managed
tools folder, then on `PATH`:

| OS | Default tools folder |
|---|---|
| macOS | `~/Library/Application Support/maruvan/tools` |
| Linux | `~/.local/share/maruvan/tools` |
| Windows | `%LOCALAPPDATA%\maruvan\tools` |

```text
tools/
└── <tool>/
    └── <version>/          a uv or venv environment (bin/ or Scripts\) or the binary itself
```

The newest supported version wins. Maruvan does not install tools into it by itself:
[`maruvan tools install`](cli.md#maruvan-tools-install) puts a Python tool there, in a uv
environment with `maruvan-install.json`, when you ask; you can also put a tool there or on
`PATH`. `maruvan tools status` shows where each tool was found. The image of a tool in a container is kept by Docker or
Podman; the folder has only `maruvan-install.json` for it.

## Log folder

[`maruvan serve`](cli.md#maruvan-serve) writes what happened to it into `serve.log` (since 0.3):

| OS | Default log folder |
|---|---|
| macOS | `~/Library/Logs/maruvan` |
| Linux | `~/.local/state/maruvan/log` |
| Windows | `%LOCALAPPDATA%\maruvan\Logs` |

Each line is a JSON object: `ts`, `level` (`info`, `warning`, `error`), `logger`, `message`, and
sometimes `data` or the `traceback` of an error. The log has the start and the end of the
server, the jobs it ran, warnings and errors. Requests are not in it, and secrets in addresses
are masked. A file of 1 MB is put aside as `serve.log.1`, and four older ones are kept. Only you
can read the files, and they can be deleted at any time. What a capture did is in the journal of
its job, see [`maruvan jobs show`](cli.md#maruvan-jobs-show).

## Environment variables

| Variable | Meaning |
|---|---|
| `MARUVAN_STORAGE` | Storage root; same as `--storage`. Wins over the settings file |
| `MARUVAN_CONFIG` | Another [settings file](#the-settings-file). Meant for tests and isolated setups |
| `MARUVAN_CREDENTIALS_DIR` | Credentials folder. Meant for tests and isolated setups; tests never use the real one |
| `MARUVAN_TOOLS_DIR` | Managed tools folder, for tests and portable installations |
| `MARUVAN_LOG_DIR` | The folder of the [log](#log-folder) of `maruvan serve` |
| `MARUVAN_UV` | The uv executable `maruvan tools install` runs; `uv` on `PATH` by default |
| `MARUVAN_PACKAGE_INDEX` | Where `maruvan tools install` and `update` ask for the newest version of yt-dlp, `https://pypi.org/pypi` by default (since 0.7) |
| `MARUVAN_CONTAINER_ENGINE` | What runs tools in a container: `docker`, `podman` or a path. By default Docker if it runs, else Podman (since 0.7) |
| `MARUVAN_PACING_FILE` | The file of the turns of hosts shared by Maruvan processes (FR-NET-15); by default `pacing.sqlite` in the cache folder. Empty: each process paces itself |
| `MARUVAN_BANDWIDTH` | The bandwidth limit of all captures together, such as `5MB` a second; `0` is no limit (FR-NET-07, since 0.7). Wins over `bandwidth` of the [settings file](#the-settings-file) |
| `MARUVAN_MIN_FREE_SPACE` | The free space a capture keeps on the disk of its package, such as `2GB`; below it the capture pauses (FR-JOB-09). By default the larger of 5 GB and 5% of the disk; `0` turns the check off |
| `MARUVAN_SHARE_FILES` | How captures [share the files](#files-that-captures-share) that they both have (FR-STO-07): `auto` (default) makes a clone, or a hard link where there are no clones; `clone` never makes a hard link; `link` makes only hard links; `off` makes copies |
| `MARUVAN_CRED_<NAME>` | The secret of a credential, instead of the one in the keyring of the system: the passphrase of the encrypted key of `client_cert:<name>`, `LOGIN:PASSWORD` of `app_password:<name>`, or the key of `api_key:<name>`. The name is upper-cased, and characters other than `A–Z` and `0–9` become `_`: `client_cert:portal-2` reads `MARUVAN_CRED_PORTAL_2` |
| `MARUVAN_CRED_<NAME>_FILE` | Path to a file with the secret of `app_password:<name>` or `api_key:<name>`, used when `MARUVAN_CRED_<NAME>` is not set |
| `MARUVAN_TG_API_ID`, `MARUVAN_TG_API_HASH` | The Telegram application keys `maruvan auth login telegram` uses instead of asking for them |
| `MARUVAN_JOB_ID`, `MARUVAN_JOB_OWNER` | Internal: set by the [MCP server](mcp.md) and by [`maruvan worker`](cli.md#maruvan-worker) for the runs they start, so the run records the job they chose in the catalog. Do not set them yourself |
| `MARUVAN_STOP_ON_STDIN_EOF` | Internal: `1` is set by the [MCP server](mcp.md) for the captures it starts. `maruvan run` then stops like a cancel when its stdin closes, that is when the server is gone. Do not set it yourself |
| `MARUVAN_PROXY` | The proxy URL with a password for a project made by `project new --proxy`: such a project has `proxy: ${MARUVAN_PROXY}`, never the password itself ([CLI](cli.md#through-a-proxy)) |
| Any `VAR` in `${VAR}` | Substituted into string values of the project file at run time; see [Project file](project-file.md#environment-variables) |

The standard proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`) apply to HTTP
requests, detection included, unless the project sets `network.proxy` or
`network.host_overrides`, or `detect` gets `--proxy`.
