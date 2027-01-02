# Interrupted and large captures

[Русская версия](../ru/guides/large-captures.md)

A big site, a bucket with millions of keys or a channel with years of messages takes hours
or days. This page covers how to estimate a capture, stop and resume it, limit it, look
inside a running crawl and keep big files manageable.

## Estimate before you start

```bash
maruvan run project.yaml --dry-run
```

`--dry-run` downloads nothing and prints the plan as JSON: the project, the strategy, an
estimate where the strategy can make one (pages from sitemaps, files and bytes of an
export) and warnings. For `web.site.http` the plan includes the crawl rules after expansion:
scope, hosts, ignore sets, robots policy and limits. When the estimate in bytes does not
fit on the disk of the storage above its reserve, the plan warns.

## Stop and resume

Stop a run with Ctrl+C or `SIGTERM`. Maruvan closes the WARC file and saves the state, then
exits with code 130:

```
interrupted; run the same command again to resume
```

Run the same command again to continue:

```bash
maruvan run project.yaml
```

This also works in other cases:

- after `kill -9` or a power cut;
- after the source blocked the run or the quota of an API was used up (exit code 7): wait
  until the block is over, or set `network.proxy`, and run the same command;
- after a file download broke off and its retries ran out (exit code 1 with "run the same
  command again to continue it");
- after a site stopped answering in the middle of a crawl (exit code 1 with "run the same
  command later");
- after the connection to a wiki, a bucket, a shared folder, an FTP server or Telegram broke off or
  timed out and the retries ran out (exit code 1), or the server went away (exit code 8);
- after a Telegram login ended in the middle (exit code 4): log in again first, under the same label;
- after the source refused a request in the middle: Telegram the history, a wiki everything, a server
  the rest of a file (HTTP 4xx, exit codes 1, 4 and 8).

When the source is gone at a resume, the command ends with exit code 8 and the interrupted capture stays:
it may be the only copy. The same is true for every other failure of a resumed run.

How it works:

- A capture is written to `<capture>.partial/` in the storage, with `maruvan-resume.json`
  and the strategy state under `.tmp/`. Only a finished capture is renamed to its final
  folder.
- A strategy with the `resumable` capability continues from its state: the crawl queue,
  the last listed key, the page of a feed, the files already copied, the received part of
  a file that `file.http` continues with HTTP `Range`. Most strategies are resumable;
  `web.page.browser` is not and starts again. The
  [strategy reference](../reference/strategies.md) lists the capabilities.
- WARC files are never appended to after a restart. A resumed capture starts a new WARC
  segment, and a segment with a broken tail is cut back to its last complete record.
- A crawl killed at any moment, and as often as you like, ends with the same addresses as one
  that was not. Only the requests on their way at that moment are sent again, up to
  `concurrency` of them, and `robots.txt`.
- When everything is saved and the run is killed while it computes the checksums, the same
  command only closes the package. This works for every strategy, and nothing is downloaded.
- A capture resumes only with the same strategy and the same options. If you changed the
  options, the interrupted capture is kept as `<capture>.abandoned/` and a new one starts.
- The same happens when `target` leads somewhere else, so that a capture never has the address of
  one source and the content of another. A warning names both addresses. Another way to
  write the same address changes nothing: capitals in the host, the usual port, letters or percent
  codes, an anchor such as `#team`, another password. Everything else counts as another address:
  `http` or `https`, `www.`, a slash at the end, and a new token or key in the link, because such a
  link may open something else. For `target.path` the place of the file or folder counts, not
  how it is written. `telegram.channel.mtproto` knows a chat by its number, not by its address: the
  capture of a [chat with a new name](telegram.md#when-the-connection-or-the-login-ends) goes on under
  the new address, and the address of another chat stops the run.
- A capture that Maruvan 0.5 or earlier began does not say what its address was. It is
  resumed as before, whatever the address in the project is. If you changed the address since, use `--fresh`.
- A capture resumes only with the `credentials` it was begun with, because two accounts do not see
  the same. When the list in the project is another one, or empty, the run stops with exit code 6 before
  it asks the source for anything, and the interrupted capture stays as it is. The message names the
  old and the new credentials, and you decide:
  - to continue, put the old ones back into the project. Maruvan knows a login by its label, such as
    `cookies:forum`, not by the account. A new login of the same account can therefore have the same
    label: log in again under it, or add the cookies with `--replace`, and run the same command;
  - to save the source with the new ones, run with `--fresh`.

  A header that the project masks with `mask_headers` counts as a credential too; its value does not. Do not
  put another account under the label of an interrupted capture: Maruvan cannot notice that. A
  capture that Maruvan 0.5 or earlier began does not say what its credentials were, and is resumed as before.
- The exception is the options a strategy declares adjustable: an interrupted capture
  takes their new values and goes on. For `web.site.http` and `web.site.browser` they are `concurrency`,
  `max_bytes`, `max_duration` and `max_query_variants`, and for `web.site.browsertrix` the first three, so you can stop a crawl, raise a
  cap and run the same command. `maruvan describe` and the
  [strategy reference](../reference/strategies.md) list them for each strategy, and the
  log of the run names the options that changed. `max_pages` is not adjustable.
- A newer version of Maruvan may find links that the version which started the crawl did
  not see, for example in event handlers. When such a version resumes a `web.site.http`
  capture, it first reads the saved pages again for links, once: a URL the crawl knows
  stays as it is, a new one is queued and saved into the same capture. Nothing is
  downloaded again; reading 100,000 pages takes a few minutes, and Ctrl+C is safe.

To start over instead of resuming:

```bash
maruvan run project.yaml --fresh
```

`--fresh` keeps the interrupted capture as `.abandoned` and starts a new one.

Only one run of a project at a time: a second `maruvan run` of the same project stops with
exit code 6 (conflict).

## See the captures of a project

```bash
maruvan captures list example-news
```

The status of each capture:

| Status | Meaning |
|---|---|
| `complete` | Finished; items that failed, if any, are listed in `data/logs/` or `data/web/logs/` |
| `partial` | Finished, but stopped early, for example by a limit; see `coverage` in the manifest |
| `interrupted` | Stopped before it finished; the next `maruvan run` resumes it |
| `abandoned` | An interrupted capture that will not be resumed |

```bash
maruvan captures show example-news
```

`maruvan captures show` prints a summary of the latest capture, or of a capture given by
id or path: status, strategy, times, size, entities. With `--json` it prints the provenance
manifest (`maruvan.json`). Add `--json` to either command for scripts.

## Limits

Limits are options of each strategy, not a common section. Two kinds work differently:

- **Stopping limits** end the capture early: `max_pages`, `max_bytes`, `max_duration`,
  `max_files`, `max_total_bytes`, `max_messages` and `max_entries`. The capture is finished, not thrown
  away: its status is `partial` and `maruvan run` exits with code 3. A `web.site.http`
  crawl can go on from it: see
  [Continue a crawl that a limit stopped](#continue-a-crawl-that-a-limit-stopped).
- **Filters** leave some items out and the status stays `complete`: `max_depth`,
  `max_file_bytes`, `max_revisions`, `date_from` and `date_to`.

`max_bytes` of `file.http` is different: a larger file stops the run with exit code 2 and
nothing is saved.

| Strategy | Limits (defaults) |
|---|---|
| `web.site.http` | `max_pages` (10000), `max_bytes` (5 GB), `max_duration` (`12h`), `max_depth` (0, unlimited), `max_file_bytes` (500 MB) |
| `web.site.browser` | The same as `web.site.http`; a page takes seconds, so `max_duration` comes first on a large site |
| `web.site.browsertrix` | `max_pages`, `max_bytes`, `max_duration`, `max_depth` as in `web.site.http`; raise them for a large site |
| `cms.wordpress.hybrid` | For the web copy, not for the data: `max_pages` (50000), `max_bytes` (20 GB), `max_duration` (`24h`), `max_file_bytes` (500 MB) |
| Wiki strategies | `max_pages` (10000), `max_bytes` (5 GB), `max_duration` (`12h`), `max_revisions` (0, all) |
| `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public` | `max_files`, `max_total_bytes`, `max_file_bytes` (no limit by default), `max_depth` (30, not for S3) |
| `feed.rss` | `max_entries`, `max_total_bytes`, `max_file_bytes` (no limit by default) |
| `telegram.channel.preview` | `max_messages`, `date_from`, `date_to` |
| `telegram.channel.mtproto` | `max_messages`, `date_from`, `date_to`, `media_types`, `max_media_bytes` (100 MB) |
| `file.http` | `max_bytes` |

Sizes accept bytes or strings such as `500MB` and `5 GB`; durations accept `30s`, `90m`,
`12h`. The `limits` section of `project.yaml` sets `max_items`, `max_bytes` and
`max_duration` once for any strategy; when `strategy.options` sets the same limit, the
stricter one applies. A capture stopped by a limit waits for you as `awaiting_input`: raise
the limit and run again. See the [project file reference](../reference/project-file.md#limits).

The import strategies also check free disk space before they copy.

### Memory of a large crawl

The memory of a `web.site.http` crawl does not grow with the site: it takes about 100 MB for
a hundred pages and for a million. The queue, the start URLs of `seeds_file`, the index and
the text of the pages are on the disk, in `.tmp/` of the unfinished capture. They take a few
kilobytes for each page, beside the saved responses, and are deleted when the capture
finishes.

When other programs use up the memory of the computer, the crawl pauses while less than
`min_free_memory` is free (default 200 MB; `0` turns the check off).

### Continue a crawl that a limit stopped

A `web.site.http` crawl that a limit stopped is a finished capture: the same command would
start a new one from the first page. To go on instead, raise the limit and add
`continue_partial: true`:

```yaml
strategy:
  id: web.site.http
  options:
    max_pages: 1000000
    max_duration: 30d
    continue_partial: true
```

```bash
maruvan run project.yaml
```

The run makes a new capture that takes what the latest capture of the project saved:

- It copies the WARC files of that capture and reads them back in the order they were
  written. Every saved response is indexed, and its links are queued as when it was
  fetched, so the queue comes out as the earlier capture left it. Nothing that was saved
  is requested again.
- Then the crawl asks for `robots.txt` and the sitemaps, as every crawl does, and goes on
  with the URLs that were left. URLs that failed in the earlier capture are tried again.
- The result is a whole capture of its own: the copied WARC files and the new ones, one
  index, one list of pages, entities of all pages. The manifest names the earlier capture
  in `parent_capture_id` and `coverage.continues`. The earlier capture is not changed.
- `max_pages` and `max_bytes` count what was read back: they have to be above what the
  earlier capture has, otherwise the run ends with exit code 2 and copies nothing.
  `max_duration` starts again with every run.
- Other options may change too. An `exclude` pattern or an
  [ignore set](websites.md#traps-and-noise) added now applies to the links that are read
  back: close a trap before the crawl goes on.
- Reading back takes minutes, not hours: no request is made, but every saved page is
  parsed again; 75,000 responses take about two minutes. Ctrl+C at any moment is safe, and
  the same command goes on.
- The disk needs room for a copy of the WARC files. Delete the earlier capture afterwards
  if you do not need it.

`maruvan run project.yaml --dry-run` names the capture the run would continue under
`continues`, with its pages, bytes and the URLs left in its queue.

The option may stay in the project. It applies only when the latest capture of the project
is a `partial` capture of `web.site.http` with the same start URL and the same `credentials`: a limit
stopped it, or the site was given up. Otherwise a new capture starts, and the log says why. When the
capture that continues another is stopped by a limit as well, the next run continues that
one.

### A disk that runs low

Every capture keeps a reserve free on the disk of its package: the larger of 5 GB and 5%
of the disk (FR-JOB-09). It does not start below the reserve, and when the disk runs low
while it runs, before a request, while a large file arrives or before an external tool
starts, it pauses: a `wait` event, the job state `waiting`, and a check every 30 seconds.
Once there is space again, the capture goes on by itself. To stop instead, press Ctrl+C;
the same command continues a resumable capture later.

When a file of the capture cannot be written all the same, because of a quota for example, the
capture stops with exit code 1 and names the file and the reason. That holds for WARC files and
for the files that Maruvan downloads. A resumable capture keeps what it has, and the same command
continues it.

`MARUVAN_MIN_FREE_SPACE` sets another reserve, such as `2GB` for a small disk; `0` turns
the check off. See [Storage and environment](../reference/storage-and-environment.md).

### Leave some of the line free

Since 0.7. A long capture can take the whole internet connection. Put a limit into your
[settings file](../reference/storage-and-environment.md#the-settings-file), and everything that Maruvan
downloads on this computer stays under it together, however many captures run (FR-NET-07):

```yaml
bandwidth: 2MB
```

The value is how much may come in a second: `2MB`, or `20Mbit` in the unit of internet providers. `0` is no limit.
For one run, set the variable instead; it wins over the file:

```bash
MARUVAN_BANDWIDTH=500KB maruvan run project.yaml
```

- A capture that runs takes a new value of the file within seconds, so you can lower the limit in the morning and
  raise it in the evening.
- The limit holds for the browser, yt-dlp, wparc and ydiskarc too. They get a local proxy of Maruvan that counts what
  they load. If you set a limit while such a program runs, it holds for the program from its next start.
- **Browsertrix Crawler on Linux is the exception**: its container does not reach that proxy. A warning says so, and the crawl
  downloads as fast as it can. On macOS and Windows the limit holds.
- The limit is an average over a few seconds. Short bursts above it are normal.
- With a low limit pages open slowly in a browser. Raise `wait_timeout` of `web.page.browser` and
  `web.site.browser`, or `page_timeout` of `web.site.browsertrix`, or a page is saved before all of it has come.
- What goes past the limit: the installation of tools and container images, messages of Telegram (its files are counted),
  and the hosts of `NO_PROXY` when an external program uses your proxy.

The limit is about your line. How often Maruvan asks one site is a setting of the project, `network.per_host_rps`.

## Look inside the crawl queue

A `web.site.http` crawl keeps its queue while it runs and while it is interrupted. If the
page count grows and grows, look for a trap:

```bash
maruvan captures queue example-news --group-by prefix
```

```bash
maruvan captures queue example-news --status queued --host example.org --limit 100
```

- `--status`: `queued`, `active`, `done`, `failed` or `skipped`.
- `--host`: only URLs of this `host[:port]`.
- `--group-by`: a summary by `host` or by path `prefix`.
- `--limit` (default 50): URLs or groups to show.

Reading the queue never changes it. When you find a trap, stop the run, add an `exclude`
pattern or an [ignore set](websites.md#traps-and-noise), and start again with `--fresh`
(changed options do not resume). The queue is gone once the capture finishes; its record
stays in `data/web/logs/crawl.log.tsv` and `skipped.tsv`, and `continue_partial` builds it
again from the WARC files.

## Where big files go

Strategies that save files share two options:

| `payload_policy` | File body |
|---|---|
| `auto` (default) | In `data/files/` and in WARC up to `payload_threshold` (default 100 MB); larger files only in `data/files/`. Since 0.5 a file that an earlier capture of the project has too is [only in `data/files/`](../reference/storage-and-environment.md#files-that-captures-share) as well |
| `both` | In `data/files/` and in WARC |
| `files-only` | Only in `data/files/`; WARC keeps the request and a `metadata` record with the response headers, size, sha256 and the file's place in the package |
| `warc-only` | Only in WARC |

They apply to `file.http`, `feed.rss` (default 20 MB), `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
`cloud.yandex_disk.public` and the uploaded files of the wiki strategies. With `auto`, a 2 GB video is stored once, as a
file, instead of twice.

Web strategies keep everything in WARC; `max_file_bytes` cuts larger bodies and marks the
record truncated, and `skip_types` leaves out video, archives or disk images entirely. Inside
one capture, a body that repeats an earlier one is stored once as a WARC `revisit` record.

## Run it in the background

A long capture can run under `nohup`, `tmux` or a service manager. `SIGTERM` stops it the
same way as Ctrl+C, so the next run resumes. For machine-readable progress, see
[automation](automation-and-agents.md).

## Related

- [`maruvan run`](../reference/cli.md#maruvan-run)
- [`maruvan captures queue`](../reference/cli.md#maruvan-captures-queue)
- [Exit codes](../reference/machine-interface.md#exit-codes)
- [The capture package](../concepts/capture-package.md)
