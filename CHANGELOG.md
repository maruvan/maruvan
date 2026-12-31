# Changelog

All notable changes to Maruvan are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[PEP 440](https://peps.python.org/pep-0440/). The packages `maruvan`, `maruvan-core`,
`maruvan-strategies`, `maruvan-schemas` and, since 0.3, `maruvan-replay` are released together
with one version.

Changes after the last release are in [`changes/`](changes/README.md), one file for each; a release puts
them here.

## [Unreleased]

## [0.6.0] - 2027-01-01

Websites that JavaScript builds are saved whole, in a browser, and one section of a site can be a project. An
interrupted capture keeps what it has when the source refuses a request, the connection breaks or the disk gets
full, and the same command goes on with it. **When a script creates projects of websites, read "Changed" before
you update**: it must name the strategy now. A site that closes addresses with wildcards in `robots.txt` may
give fewer pages than before, see "Fixed".

### Added

- **Websites that JavaScript builds are saved whole** (`web.site.browser`, ADR-0005, ADR-0056): the crawl of
  `web.site.http` in an installed Chrome or Edge. Every page is opened in a tab, runs its scripts and is
  scrolled, and the links that it shows then are followed, also addresses such as `/#/about`. Documents and
  other files are downloaded over HTTP. Scope, sitemaps, `robots.txt`, limits, `goal` and resuming are the same.
  It works with a browser profile, so a whole site can be saved with your login. A page takes 2 to 5
  seconds. It needs the extra `maruvan[browser]`.
- **Detection knows a site built by JavaScript** (FR-DET-13): when the page has almost no text and only a script
  can fill it, the candidate has `rendering: javascript` in `attributes`, `evidence` says why, and
  `web.site.browser` is recommended. `web.site.http` warns that such pages would be saved empty.
- **One section of a site** (FR-CRW-22): `maruvan project new URL --scope section` drafts a project that
  saves the page at the address and the pages under it, such as `https://example.org/news/` or one project on a
  code hosting site, and nothing beside them. It works in a list (`--from-file`) and in the tool
  `create_project` of the MCP server too.

### Changed

- **A website now has two strategies, so a script must say which one to take.** `maruvan project new URL`,
  also with `--scope section` or `--from-file`, and the first run of a project without `strategy.id` stop with
  exit code 2 for a website unless `--strategy` or `--policy recommended` is given (FR-STR-03). In a
  terminal `project new` asks. Projects that were saved before go on with the strategy of their last run,
  as long as their `target` is the same.
- `logs/skipped.tsv` lists the first 1000 addresses of the sitemaps that `scope` and `exclude` leave out. The
  others are only counted in `coverage.skipped`, so a small section of a site with millions of pages does not
  swell the capture (`web.site.http`, FR-CRW-21).

### Fixed

- **A source that answers HTTP 4xx in the middle no longer deletes what is saved** (FR-JOB-06, FR-JOB-07). The
  same command goes on with the interrupted capture:
  - `wiki.*`: the pages that were found stay when the wiki begins to refuse everything. The next run also asks
    again for the pages that the wiki refused in that run.
  - `file.http`: the received part stays when the server refuses the rest of the file.
- **On Windows a project can be run again after its run was killed** (FR-PRJ-14, FR-JOB-06). After a crash, a power
  cut or a restart of the computer every run of the project, also a scheduled one, stopped with `is already
  running` until `.lock` was deleted by hand. Maruvan asks Windows now whether that process still runs, as on
  Linux and macOS, and goes on with the interrupted capture. The same holds for a killed `maruvan storage move`.
- **A project imported from a package that was made on Windows runs without `--force`** (FR-IMP-06, FR-PRJ-03). The
  next `maruvan run` with the user's own project file stopped with `was changed since the last run`, although nobody
  had edited the project: only the line endings differed. On Windows the stored project also got empty lines between
  its lines.
- **On Windows `file_sha256` of a manifest is the checksum of `project.yaml` in the package** (FR-PRJ-08). The two
  differed, because the file got other line endings than the text that was measured. `maruvan verify` and the checksums
  of BagIt were right. The archive that `maruvan view` and `maruvan serve` give to the player had the same fault in its
  description; an exported WACZ did not.
- **On Windows a capture of `web.site.*` or `wiki.*` that cannot create its archive leaves no `.partial` folder**, and
  the reason why `maruvan tools install` failed is shown also when it has letters outside the code page of the system.
- **A lost connection no longer deletes an unfinished capture of `telegram.channel.mtproto`** (FR-JOB-07). The
  capture is kept, and the same command continues it (exit code 1, or 8 when Telegram cannot be reached); a
  scheduled run is tried again by itself. A file or a comment thread is no longer given up because of the
  connection, and a run no longer hangs when a request comes while the connection is being restored. The capture is
  also kept when Telegram has an error of its own (5xx), and when the login or the access to the chat ends in
  the middle (exit code 4): log in again and run the same command.
- **An unfinished capture of `telegram.channel.mtproto` stays when Telegram refuses a request or the chat is gone**
  (FR-JOB-07). An error 4xx in the middle of a run (exit code 1), or a chat that was deleted or renamed
  before the capture was resumed (exit code 8), deleted all that was saved, which may have been the only copy.
  A resumed capture also stops when its address leads to another chat now: the messages of both came into
  one capture before.
- **An interrupted capture stays when it cannot be resumed** (FR-JOB-06), for example because the source is gone
  (HTTP 404), or because its browser or its login is missing (exit code 4). It may be the only copy, and one more
  run deleted it. `--fresh` starts a new capture.
- **An interrupted capture no longer goes on under another address** (FR-JOB-06). When the address in the project
  was changed before the capture was resumed, it ended as a complete capture of the new address with the
  content of the old one, for every strategy that can be resumed. Now the interrupted capture is kept as
  `.abandoned`, a warning names both addresses, and a new capture starts. Another way to write the same address,
  or another password, changes nothing. A capture that an earlier version began does not say what its address
  was and is resumed as before: use `--fresh` if you changed the address since. `telegram.channel.mtproto` knows
  a chat by its number, so the capture of a chat with a new name still goes on under its new address. Another
  strategy that checks its source itself can say so with `checks_source`.
- **An interrupted capture no longer goes on with another login** (FR-JOB-06). When `credentials` of the project were
  changed before the capture was resumed, one capture got what two accounts see and named only the second. Without
  any credentials it even lost the warning about personal data before an export. Now the run stops with exit code 6,
  before it asks the source for anything, and the interrupted capture stays as it is: put the old credentials back into the
  project to continue it, or use `--fresh` to start a new one. A login that ended is no change: log in again under the same
  label and run the same command. A capture that an earlier version began does not say what its credentials were
  and is resumed as before.
- `continue_partial` of `web.site.http` no longer takes the saved pages of a capture that was made with other
  credentials (FR-JOB-08): a new capture starts, and the log says why.
- **A capture that cannot write its files fails** (NFR-REL-01). `web.site.http` took
  a WARC file that could not be written for a page that it cannot read. It went on, and the capture was
  `complete` with exit code 0: empty on Windows when the path of the file had more than 259
  characters, and without a part of the pages when a disk got full. `storage.ftp` blamed the network, and the
  other strategies stopped with `unexpected error`. Now every strategy that writes WARC stops with exit code 1 and
  `cannot write …`, which names the file and the reason. When the file cannot be made at all, that is before the first request. After
  a disk that got full the partial capture is kept, and the same command continues it without losing a page.
  Look at the captures that were made on a full disk or with a long path on Windows: a `complete` one with
  `errors` in `stats` may miss pages. Make a new one.
- **A downloaded file that cannot be written is named too** (NFR-REL-01, FR-JOB-06). On a disk that got full
  `storage.ftp` took each file for one that the network lost, and finished the capture as `partial`
  without them. `file.http`, `storage.s3.public`, `cloud.nextcloud.public`, `cloud.gdrive.public`, the wikis,
  `cms.wordpress.api` and both Telegram strategies stopped with `unexpected error`. The same happened on Windows when
  the name of one file made its path too long. Now all of them stop with exit code 1 and `cannot write …`, the
  partial capture is kept, and the same command continues it without losing a file. `file.http` goes on
  from the bytes that came. A `partial` capture of `storage.ftp` whose `logs/skipped.tsv` says `network` may
  come from a full disk: make a new one.
- On Windows the message about a path that is too long says how long it is and what helps: a storage with a
  shorter path, or [long paths turned on](docs/reference/storage-and-environment.md#long-paths-on-windows).
- An interrupted capture of `file.http` that had saved its file already could have it twice after the resume,
  as `report.pdf` and `report-1.pdf`. Now it has one (FR-JOB-06).
- **The sitemaps of a site that has moved to another host are taken** (`web.site.http`, FR-CRW-21). When
  the start URL redirects to another host, the sitemaps were read before the crawl knew the new host. The
  pages that only they name were left out as `out_of_scope`, and the capture looked complete. Now the
  redirects of the first start URL come first. The crawl then reads the sitemaps of that URL and of the
  address where its redirects end, with the `robots.txt` there; before, the second ones were read only
  when the old host led to them. That also counts for a redirect from `http` to `https`. When another
  start URL leads to a new host later, the sitemaps are read once more. A dry run follows the first start
  URL too, so `estimate.pages` and the hosts of the plan are those of the capture. Make a new capture of
  such a site; an interrupted one reads the sitemaps again when it is resumed.
- **A crawl of one part of a site takes its pages from all sitemaps** (`web.site.http`, FR-CRW-21). Every
  address of the sitemaps counted for `max_pages`, also those that `scope`, `include` and `exclude` leave
  out. When a large site named more than `max_pages` other pages first, the pages of the section that only
  a later sitemap names were missing from a capture that looked complete. Only the pages that the
  project keeps count now, in the capture and in the dry run. Make a new capture of such
  a project; an interrupted capture reads the sitemaps again when it is resumed.
- A warning says when `max_pages`, `max_bytes` or `max_duration` ended the reading of the sitemaps, and how
  many were not read to the end; a dry run warns about `max_pages` too (`web.site.http`, FR-CRW-21).
- The dry run of a website counts only the pages of its sitemaps that the project keeps (`scope`, `include`,
  `exclude`). Before, one section of a site was estimated as all of it.
- When the start URL redirects from `example.org` to `www.example.org` or back, the pages of the sitemap
  are asked for at the address it names, without a redirect for each (`web.site.http`, FR-CRW-20).
- **Links to the host of a later start URL are followed** (`web.site.http`, FR-CRW-01). In a project with
  several start URLs a page of the first one may link to a host that only the redirect of another one
  brings into the scope. Such a link was found before the redirect and left out as `out_of_scope`; when no
  other page had it, the page was missing, and the capture looked complete. Now these links are queued
  after the other pages, under all rules of the project. So are the pages at that host that only scripts
  name, the files there that `external_requisites: false` left out, and the links of pages there that were
  read before the redirect, as the target of another redirect, in a frame or with `external_links: depth1`.
  `web.site.browser` does the same. Make a new capture of such a site; an interrupted one takes the links
  back when it is resumed.
- **A page such as `/#/about` is saved as itself** (FR-DET-01, ADR-0056). `maruvan project new
  'https://example.org/#/about' --scope page` saved the home page without a word, because the part of the
  address after the `#` was dropped, in `web.page.browser` too. Now such a link is found as a page of the site,
  also without `--scope page`, and two of them in a list are two projects. The site around it is still
  `https://example.org/`, and an anchor such as `#team` is still dropped. Only a browser can open such a page:
  `web.site.http` says so in its assessment, and a project that uses it for one gets a warning. A secret in such
  an address, as in `#/reset?token=…`, is masked (FR-REC-02).
- **Rules with wildcards in `robots.txt` are followed** (FR-NET-06, ADR-0006). `web.site.http`,
  `web.page.browser` and `telegram.channel.preview` took `*` and `$` for letters of a path, so
  `Disallow: /*/tree/` closed nothing. Now the rules are read as RFC 9309 says: the longest rule that
  fits decides, `Allow` when two are equally long, all groups for `Maruvan` (or for `*`) count together,
  and a blank line does not end a group. **A new capture may have fewer pages than the one before**, and
  the run stops with exit code 2 when such a rule closes the start URL; the comparison of captures does
  not call the pages left out gone. `save_disallowed_seeds: true` or `network.robots_policy: ignore` saves
  them, when you decide so.
- `telegram.channel.preview` asks `robots.txt` about every page of the channel (FR-NET-06). It opened
  `t.me/<name>` without asking; when only that page is closed, it is left out, and the title and the
  description come from the feed. A resumed capture reads `robots.txt` again, and one whose feed is closed by
  then ends as partial with the messages it has.
- A `Crawl-delay` with a fraction, such as `1.5`, is honored. It was ignored.
- **`wiki.*`: a list that the wiki keeps closed no longer ends every run** (FR-JOB-07), such as the pages of one
  namespace or space, the files or the log of MediaWiki. The capture has the rest of the wiki and ends as `partial`
  with exit code 3; `coverage.failed_lists` names the list and the reason.
- `telegram.channel.mtproto` gave up a file when its reference had expired, which happens in long runs and with
  large files. The message is asked for again now, as the documentation says, and the download goes on where it
  stopped. Such files were reported as failed, and the capture was partial; a new full capture gets them.
- `telegram.channel.mtproto` with `max_messages` lost media and comments when it was interrupted and new messages
  came before it was resumed (FR-JOB-06). The messages that the capture has get what they miss now, also when
  the history does not show them again. A file whose message was deleted in between is reported as failed, and
  the capture is partial. Before, it was `complete` without the file.
- `telegram.channel.mtproto` lost the photo of the chat without a word when it was interrupted while it downloaded it,
  and a process that was killed at the very start could turn an incremental capture into a full one
  (FR-JOB-06). A resumed capture gets both right, also one that an earlier version began.
- `telegram.channel.preview` lost files without a word when it was interrupted while it downloaded the media of a
  page (FR-JOB-06): the resumed capture had the messages without them, was `complete`, and called the files
  `saved_elsewhere`. Now it downloads what is missing, and the fonts and images of a style too. An interrupted
  capture of an earlier version gets its media when it is resumed. A finished one stays as it is: a new full
  capture has the files.
- `telegram.channel.preview` with `max_messages` was `complete`, with exit code 0, when it reached the limit on the
  last page and left messages out (FR-JOB-16). It is partial now, as with `telegram.channel.mtproto`.
- A capture of `telegram.channel.preview` that was interrupted after the last page of the feed does not read the
  feed again when it is resumed (FR-JOB-06). It lost the counters of the channel, and all that it had when the
  feed did not open any more.
- A crawl over HTTP kept its speed only until the first slow page: requests that found the queue empty for
  a second did not come back, and the rest was downloaded with fewer at a time than `concurrency` allows.
- The rules that find links have the number 4 (`web.site.http`, FR-CRW-14), as they should have had in 0.5.0. A
  crawl that a development version between 0.4.1 and 0.5.0 began and that was interrupted could miss links.
  An interrupted capture of 0.5.0 misses nothing, but when it is resumed, its saved pages are read once
  more. Nothing is downloaded again for that.
- A page with a title of more than 300 characters gave a project file that did not pass its own check
  (FR-PRJ-06). The title of a draft is now cut at a word.
- `maruvan notifications list --json` and the page Monitoring could give a number of unread notifications that did
  not fit the list beside it, such as 1 with an empty list, when a run ended at that moment (FR-SCH-04). The list
  and the number are read at one moment now.

## [0.5.1] - 2026-12-29

A fix for Windows, where no capture worked. On Linux and macOS nothing changes.

### Fixed

- **Captures work on Windows** (NFR-REL-01). Every run there failed at its start with `OSError: [Errno 9]
  Bad file descriptor`, before the first request: Windows flushes only a file that is open for writing to the
  disk, and Maruvan opened it for reading.

## [0.5.0] - 2026-12-29

Projects that run by themselves and tell what changed at the source, captures of only what changed,
and the settings of a project in the interface. **When a project file has a section `schedule`, read
"Changed" before you update**: the project begins to run by it.

### Added

- **What changed at the source** (FR-VER-03, FR-VER-04, FR-VER-05, FR-VER-07, ADR-0049): a new capture
  of a project is compared with the earlier ones, and `maruvan run` says how many objects are new,
  changed, back and, for FTP, S3, Nextcloud, Yandex Disk, Google Drive, MediaWiki, DokuWiki, Confluence,
  XWiki, Wiki.js, WordPress, Telegram and websites, gone. A file or a page is gone only when the capture read the
  whole list of its folder or wiki; a WordPress record, a Telegram message, a page of an XWiki or of a website when the
  source is asked about it and does not have it. What the project leaves out, a refused download, a folder
  that cannot be read, a lost link and a limit do not count. The captures say what they checked in
  `coverage.checked` of the manifest (version 1.2) and in `normalized/checked.jsonl.gz`.
- **`maruvan captures diff`** compares two captures of a project (FR-DIFF-01, FR-DIFF-02, FR-DIFF-03): it lists
  what is new, changed, gone, back and missing, says what changed in each object, and with `--text` shows
  the words that differ. Without capture ids it compares the last two. A page that a capture only missed is
  not listed as gone.
- **`maruvan captures state`** shows what a project had at the time of a capture or on a day, also what that
  capture missed or only named, and what was gone by then. **`maruvan captures history`** shows when one page,
  message or file came, changed and went, and with `--text` the words that differ (FR-VER-06).
- **The tab Changes in the interface** (FR-DIFF-01, FR-DIFF-02, FR-DIFF-03) shows the same for any two captures:
  the words that differ are marked, and every object opens with its earlier version. The list of
  captures says how many things changed in each.
- **Earlier versions in the viewers of the interface** (FR-VIEW-24, FR-VER-06): messages, files, posts and
  the pages of a website say when a capture found them changed or gone, and **History** opens every version
  with the words that differ. A list next to the choice of the capture has what was gone by then.
- **The same page in another capture** (FR-VIEW-13): choose another capture, and the message, file, post or
  page of the website that was open opens in it.
- **Captures of only what changed** (FR-VER-02, FR-VER-08): `maruvan run NAME --incremental` does not download
  again what an earlier capture has, for websites (`web.site.http`), WordPress (`cms.wordpress.api`), wikis
  (`wiki.*`), FTP, S3, Nextcloud, Yandex Disk and Google Drive (with an API key). A website is asked for each page with the version of the
  earlier capture, and a page that it answers with 304 is not sent. A wiki is asked only for the version of
  each page; a page that changed is saved with its whole history. The lists of a WordPress site are read
  whole, and only the media files that are new or changed are downloaded. The new capture names the one before it, and the viewers,
  the history, the comparison, the HTML view and the WACZ of a website show everything, from the capture that
  has it. The run makes a full capture, and says why, when there is
  nothing whole to go on from. In the interface it is the button **Save only what changed**, in the MCP server
  `incremental` of `run_project`.
- **Schedules** (FR-SCH-01, FR-SCH-02, FR-SCH-03, ADR-0050): a project is saved again by itself, by an interval
  (`every: 1d`) or by cron, only in the hours you allow, whole or only what changed. The section `schedule` of
  the project file says when; `maruvan schedule set|remove|pause|resume|list` changes and shows it.
  `maruvan worker` and `maruvan serve` run what is due, and `maruvan schedule tick` does it once, for cron and
  systemd. Runs missed while the computer was off are made up for by one. A project does not run twice
  at the same time. A project from a package of somebody else (`maruvan import`) waits until you resume its
  schedule, and the MCP server names a new schedule in its question before a capture. One that an agent
  stores, or whose project an agent changes, is paused until you say yes to that question (FR-AGT-23, ADR-0054).
- **Monitoring in the interface** (FR-SCH-01): the projects with a schedule, their next and last runs, pause and
  continue. The page of a project has the form of its schedule.
- **A scheduled run survives a bad network** (FR-JOB-07, FR-NET-08): it is tried again after one minute and
  after ten more. Without any connection, `maruvan worker` and `maruvan serve` keep all jobs that need the
  network in the queue until there is one.
- **Notifications** (FR-SCH-04, FR-STO-16, ADR-0051): Maruvan notes what the captures of a scheduled project found
  new, changed and gone, the scheduled runs that failed or wait for you, and captures that an integrity check found
  damaged. `maruvan notifications list` and `read` show them, and `maruvan worker` and `maruvan schedule tick`
  print them. The section `notify` of the project file, or `maruvan notifications rules`, says what a
  project tells: from how many objects on, and from which share of the words of a text on. A failure that
  repeats is one notification. Nothing is sent anywhere.
- **What happened, in the interface**: the page Monitoring lists the notifications and every other capture with
  changes, the menu counts those that you have not read, and the page of a project has the form of its rules.
- **Rules for how many captures to keep** (FR-SCH-06, ADR-0052): the section `keep` of the project file, or
  `maruvan captures keep`, says which captures stay: the last ones, and one a day, a week, a month or a year. After
  a new capture the others go to the trash, and `maruvan captures prune` moves them at once. A capture with the last
  copy of something, with an annotation, or that an incremental capture needs stays whatever the numbers say.
  Only `maruvan trash empty` deletes. A project from a package of somebody else warns about such rules, and
  the MCP server names new ones in its question. In the interface they are above the captures of a project.
- A capture of a project with such rules takes over from the captures before it what these found gone, so the
  history still knows it, with its date, when they are not here any more.
- The project format is 1.3: `schedule.every` takes months (`1mo`), `schedule.full_after` says after how many
  incremental captures a full one is made, `notify` has the rules of the notifications, and `keep` those for the
  captures that stay.
- `maruvan captures diff --text --json` says for a changed text which share of its words differs (`text_share`).
- `maruvan captures delete` does not leave an incremental capture without the ones it needs: it names them and
  stops, unless `--with-dependents` deletes them too. `maruvan export` and `maruvan import` name the captures
  that an incremental one needs; the HTML view and the WACZ take what they need from them.
- A WordPress capture is partial, and says so, when the site shows records of an earlier capture that
  its lists did not have (`cms.wordpress.api`, FR-VER-04). wparc stops at an empty page in the middle of a
  list and does not report it, so such captures looked complete.
- A Telegram capture with your account is partial, and says so, when Telegram shows messages of an earlier
  capture that its history left out (`telegram.channel.mtproto`, FR-VER-04).
- `web.site.http` saves the pages and documents of earlier captures that no link leads to any more
  (FR-VER-04): it asks the site about them after the last link, under the rules and limits of the project.
- `wiki.xwiki.api` saves the pages of earlier captures that the list of the wiki leaves out (FR-VER-04):
  XWiki drops closed pages from it without a word, and many of them in a row look like its end.
- Strategies get the objects that earlier captures of the project saw from `ctx.previous` (plugin API 0.3),
  and the versions that those captures have, for incremental captures.
- **Full captures share the files that did not change** (FR-STO-07, ADR-0053): a file that an earlier capture of
  the project has too takes no new space. It is a clone on APFS, Btrfs and XFS, a hard link on HFS+, ext4 and
  NTFS, and a copy where the disk has neither, such as ExFAT. Two full captures of an unchanged folder of 1 GB
  took 0.2% more than one. Every capture is still whole, and deleting one changes nothing in another.
  `maruvan import` and `maruvan storage move` do the same. `MARUVAN_SHARE_FILES=off` turns it off.
- **Templates of projects** (FR-PRJ-11, ADR-0054): `maruvan project new URL --template telegram-daily` fills in a
  schedule and other sections. Built in are `telegram-daily`, `site-weekly`, `folder-daily` and `page-daily`;
  `maruvan templates save` makes your own from a project, `maruvan templates list` and `show` print them. The sections
  go into the new file as they are written, with their comments. The interface offers those that suit the
  link, `create_project` of the MCP server takes their names, and `--from-file` makes a whole list of one kind.
- **Settings of a project in the interface** (FR-VIEW-04, FR-PRJ-03, ADR-0055): the tab **Settings** has a form and
  the text of `project.yaml`, and both write the same file. A file with an error is not saved, and the error
  names its line. A file that somebody else changed meanwhile is not overwritten.
- **`maruvan project upgrade`** brings project files to the newest format (FR-PRJ-13): only the version
  changes, and the file as it was is kept beside it. A file that would have an error is left alone.

### Changed

- **With `payload_policy: auto`, a file that an earlier capture of the project has too is no longer written into
  WARC again** (FR-REC-04, FR-STO-07). It is in `data/files/`, and WARC keeps the request and a `metadata` record,
  as for files over `payload_threshold`. Set `payload_policy: both` to have it in both places in every capture.
- **Projects that have a `schedule` section already start to run by it.** Earlier versions accepted the section
  and did nothing. Look at `maruvan schedule list` after the update, before you start `maruvan worker` or
  `maruvan serve`, and stop what you do not want with `maruvan schedule pause` or `remove`. If cron runs the same
  project, keep one of the two.

### Fixed

- **Raising a limit in the interface keeps the rest of the project file as you wrote it** (FR-PRJ-03). A file
  with another indentation was formatted anew.
- **Your own project file no longer undoes a change made in the interface**, such as a raised limit
  (FR-PRJ-15). After a run from the storage, for example with **Save again**, `maruvan run FILE` replaced the
  changed copy without a word. Now it stops with exit code 6 and names `--force`.
- The pages of the interface no longer get wider than a phone when the list of captures has a long line
  (FR-UI-08), or when the interface is in Armenian.
- The search of the interface no longer stops at a page when a new capture comes in while **Show more** is
  pressed twice (FR-SRCH-02).
- **Show more** in the lists of the interface no longer does nothing when something changes in the storage
  while the next page is on its way, such as when a capture ends or is deleted (FR-UI-05).
- **Show more** also works while a list is being read again: the list gets the change first, and then the next
  page. The click did nothing, or left the jobs and the projects as they were before the change (FR-UI-05).
- **The current version of a DokuWiki page keeps its author, time and comment** in wikis whose template links
  to it by its number, such as "vector" (`wiki.dokuwiki.api`). They were lost, and its text was saved twice.
  The next capture of such a wiki has them; captures that are already saved stay as they are.
- wparc 1.0.9 is no longer accepted: it ignores the login of a project and sends a wrong one, so a
  WordPress capture with `app_password` was one without it. `maruvan run` stops with exit code 4
  and says how to install 1.0.10, which `maruvan tools install wparc` gives.
- **A WordPress capture that lost the end of a list no longer looks complete** (`cms.wordpress.api`).
  wparc stops at an empty page, which WordPress gives when a visitor may read none of its records, and does
  not say that more pages follow. Such a capture, also the first one of a project, is now partial (exit
  code 3) and names the route and the page; `coverage.skipped` has the reason `route_cut_short`.
- A route of a WordPress site that answers 401 or 403 after its first page counts as failed, and the
  capture is partial. It was reported as not public, in a complete capture without its records.
- A picture that a capture has at two addresses is shown when the first of them ends with a masked
  secret, such as `?token=<masked>`: the feed of a channel left it out (FR-VIEW-06). The list of WARC
  records shows such an address as it is in the file, not as `?token=masked` (FR-VIEW-61). Captures that
  are already saved need no change.
- **A Telegram channel with custom emoji is no longer reported as incomplete**
  (`telegram.channel.preview`). Telegram puts a hidden "not supported" block into every post with
  custom emoji or a sticker, and Maruvan counted such posts as messages with unavailable media, so a
  capture that lacked nothing was partial (exit code 3). A post that the web preview really does not show
  still counts. Captures made before keep their status and their marks: save the channel again.
- **A capture of an XWiki no longer stops at a run of closed pages** (`wiki.xwiki.api`). XWiki leaves the
  pages that a visitor may not view out of its list without a word, and since July 2026 (18.7, late releases of
  17.10 and 18.4) they stand next to each other there. Maruvan took 200 of them in a row for the end of the
  list, saved the few pages before them and reported a complete capture. Now it reads on, and warns when the
  wiki has such runs. Save the wiki again if a capture has fewer pages than you expect.
- The attachments of hidden XWiki pages are saved (`wiki.xwiki.api`). Newer versions of XWiki leave them out
  of the list of attachments, so they are now read together with their page.
- Animated and video stickers of a Telegram channel are saved as files of their messages
  (`telegram.channel.preview`). They were only in the web copy, and the message was marked as one with
  unavailable media.
- **A website crawl no longer loses pages without a word** (`web.site.http`). These captures looked
  complete; save the site again, or resume an interrupted capture, which reads its saved pages again:
  - a site with an international name, such as `пример.рф`: its links in letters and in punycode were
    those of two sites (FR-CRW-01). `network.host_overrides` takes both spellings too;
  - a gallery or an archive whose pages differ only in the numbers of their links: they were taken for
    copies of the first one (FR-CRW-13);
  - the links that came after an address with a mistake, such as `http://[::1/x`, and the text after it,
    also in wiki pages and HTML letters;
  - links with `&section=`, `&copy=`, `&region=` and the like, which Python 3.12 read as `§ion=`, also in
    WordPress records and HTML letters;
  - pictures of `srcset` with a comma in the address, also in WordPress records;
  - sitemaps with an empty line at the start or with another mistake in the XML. A warning names those that
    a crawl cannot read.
- The rules of a `robots.txt` that comes compressed or starts with a byte order mark apply (FR-NET-06).
  Maruvan saved the pages it closes (`web.site.http`, `web.page.browser`).
- A public site cannot make a crawl save an answer of your computer or of a device in your network: a
  link to such an address is skipped with the reason `internal_address` (`web.site.http`, FR-CRW-02).
- A pattern of your own ignore set may refer to its groups (`\1`) and have flags (`(?i)`): the first never
  matched, the second stopped the run (FR-CRW-04).
- **A site with `www.` and without it is one site** (`web.site.http`, FR-CRW-20). Links and sitemaps
  that named `www.example.org` in a project for `example.org`, or the other way round, were left out as
  `out_of_scope`, and pages that nothing else linked to were lost without a warning. They are saved now,
  once, at the host of the project, and the viewer opens such links. An interrupted capture takes them
  when it is resumed; make a new capture of a site that is already saved. When the two are different
  sites, `exclude` keeps the other one out.
- A sitemap that redirects, such as from `http` to `https`, is read where it leads (`web.site.http`).
  Its pages were left out.
- **All parts of a large sitemap index are read** (`web.site.http`, FR-CRW-21). A crawl read 10 sitemaps
  of a site, the index included, and said nothing about the others, so the pages that only they name were
  missing from a capture that looked complete. The limit is 1000 now, only a guard against an index without
  an end; sitemaps beyond it are counted in a warning and in `coverage.skipped` (`sitemap_limit`) and
  listed in `logs/skipped.tsv`. Make a new capture of a site with a large index; an interrupted capture
  of an earlier version goes on without the other parts.
- Packed sitemaps (`sitemap.xml.gz`) are read (`web.site.http`). They were saved, but their pages were
  left out.
- A dry run of `web.site.http` keeps to `per_host_rps` and `Crawl-delay` while it reads sitemaps, for a
  minute at most, and warns when it did not read all of them.
- **A site that wants a client certificate no longer ends a run with a traceback** (FR-AUTH-10). With TLS 1.3
  the refusal comes only after the handshake, and `maruvan run` stopped with a bare `ssl.SSLError`. Now it ends
  with exit code 4 (8 for `web.site.http`), says that the server requires a certificate and names
  `maruvan auth add client_cert`; it does not ask again. Any other TLS failure after the handshake counts as a
  network error: the request is repeated, and a download goes on from where it broke off.
- **An answer that breaks off no longer ends a run with a traceback** (FR-JOB-07), as it did for wikis,
  `storage.s3.public`, `cloud.nextcloud.public` and others. It is asked for again; when it breaks off every
  time, the run ends with exit code 1 (`error_class` is `network`) and no longer takes it for a wrong
  address of the API of a wiki. An object of a bucket, or a file or a folder of a share, that never comes
  whole is left out as `failed:network`, and the capture goes on.
- **A connection that breaks off, a timeout or a server that goes away no longer throws away what a capture
  has saved** (FR-JOB-07). The partial capture of a resumable strategy is kept, also when the server is
  still away the next time, and the same command goes on with it. Runs by a schedule try again after
  a timeout too.
- **An FTP server that times out or hangs up** (`storage.ftp`) ends the run with exit code 1 and
  `error_class` `network`, not with an unexpected error, and what a capture has saved is always kept
  (FR-JOB-07). One that refuses the connection gives exit code 8 for a capture that goes on too.
- An answer whose body is not in the `Content-Encoding` that it names, such as `gzip` with plain text, no
  longer ends a dry run with an unexpected error, but with exit code 1 and what is wrong. The body of a
  redirect in such an encoding is written to WARC as it came; it was unpacked under the header of a
  packed one (FR-REC-01).
- **A file name with a Unicode line separator or a space of another kind at its end no longer makes a package
  that fails its own check** (FR-STO-05, FR-STO-12). A file such as `report` with a no-break space at the end, or
  with U+2028 or U+0085 inside its name, was saved under that name, and `maruvan verify` and bagit-python reported it as
  missing. In the package such a character is `_` now, and the spaces are cut off; the title of the entity keeps
  them. This holds for files by URL, FTP, S3, Nextcloud, Yandex Disk, Google Drive, mail, Google Takeout,
  wikis and media of WordPress. A long name that was cut right after a space is repaired too. The next
  capture of such a project does not count these files as changed.
- `maruvan verify` ends a line of a manifest only where BagIt does, at LF, CR or CRLF, so captures of earlier
  versions with such names pass the check. bagit-python still reports them: it takes other characters for the end
  of a line too.
- A package refuses a file name that its manifest cannot hold, whatever strategy or plugin gives it
  (`PackageWriter.path` and `register`). A file that an external tool named so is renamed, with a warning.
- Files on an FTP server whose names have such a line separator are no longer left out (`storage.ftp`).

## [0.4.1] - 2026-12-25

Fixes for sites that drop connections and for WordPress sites that a capture never finished.

### Changed

- `maruvan tools install wparc` installs wparc 1.0.10 instead of 1.0.8. It follows
  `network.per_host_rps` and the option `workers`, which 1.0.8 cannot. An installed wparc from
  1.0.8 on still works; `maruvan tools update wparc` replaces the one that Maruvan installed.

### Fixed

- **A WordPress capture no longer hangs** on a site with a route that gives the same list for every
  page, such as `/pll/v1/languages` of the Polylang plugin (`cms.wordpress.api`). wparc before
  1.0.10 reads such a route forever; Maruvan notices it, stops with exit code 4 and says to
  update wparc. `maruvan tools update wparc` installs 1.0.10, which reads such a site to its end.
- The progress of a WordPress capture shows the page of the route that is read, so a long route
  does not look like a hang.
- The version of a tool installed with `setup.py install` (an `.egg-info` folder) is read: an
  unsupported wparc 1.0.5 passed as a tool of unknown version.
- The interface no longer keeps an old answer when something changes while a page is loading
  (FR-UI-05). The search said "Nothing was found" about a capture that had just come into the index,
  until the page was loaded again.
- `maruvan tools install` names the real size of wparc and ydiskarc before it asks: about 20 MB
  each, not 5 MB.
- A site that drops the connection inside the TLS handshake is no longer reported as a site with
  an invalid certificate (FR-DET-08). The interface, `maruvan detect` and the MCP tools say that the
  connection broke off and to try again, and offer to go on without the certificate check only for a
  certificate that failed it. The detection result has the new optional field `connection_lost`,
  and its availability is then `unreachable`. A TLS failure of another kind, such as a site that supports
  only old versions of TLS, has a message of its own in the interface.
- A site with `ssl` or `certificate` in its address that cannot be reached, and one that does not
  answer the TLS handshake in time, are `unreachable`, not `tls_error`.

## [0.4.0] - 2026-12-25

Viewers for channels, folders, blogs and the files of a capture, and a search over everything that
is saved, the text of documents included.

### Added

- **A channel as a feed** in the interface (FR-VIEW-06, FR-VIEW-20 to FR-VIEW-23, FR-VIEW-25,
  FR-VIEW-26, ADR-0041): a capture of a Telegram channel, group or chat opens as its messages, from
  any place and any date, also with 100,000 of them. Albums, players for video and voice, polls,
  reactions, link previews, comments as a discussion, replies and links that lead to the message
  inside the capture. Search as in `maruvan search`, filters by kind of media and period, a
  gallery of all media. Every message has a link of its own (FR-VIEW-05).
- **Folders and files as a file manager** (FR-VIEW-30 to FR-VIEW-33, ADR-0042): a capture of a
  cloud folder, an FTP server, an S3 bucket, Google Takeout or one file opens with a tree of folders,
  a list or tiles, four orders and a search by name, also with 100,000 files. Pictures, video,
  audio, PDF, text in any encoding, Markdown and CSV are shown in the page. Every file has
  its dates, sizes and checksums, a mark when a checksum is not that of the source, and the reason
  when it was not saved.
- **A WordPress site as posts and pages** (FR-VIEW-40, FR-VIEW-41, FR-VIEW-43, ADR-0043): a capture of
  `cms.wordpress.api` opens with its posts, filtered by category, tag, author, date and words, and
  its pages in the order of the site, also with 50,000 posts. A post has its saved pictures, video
  and audio, tables and the comments as a discussion. Links to the same site, whatever their
  scheme or marks, open the post, the page, the comment or the file inside the capture. The media
  library shows the files as tiles, by type, and names the post of each.
- **The files of a capture** (FR-VIEW-04, FR-VIEW-60, FR-VIEW-61, ADR-0044): every project has the tab
  **Capture files** with everything in the package, what each file is for, and its checksum. A
  file up to 100 MB is compared with the manifest when it is opened; lost, changed and added
  files have a mark. The job log is shown as events, with a filter for warnings and errors. A WARC
  file opens as its records, with a search by address and a filter by type; a record has its HTTP
  and WARC headers, its content and links to the records that belong to it.
- **Search in everything** in the interface (FR-SRCH-02, FR-SRCH-04, FR-SRCH-05, ADR-0045): posts,
  messages, pages, comments and names of files of all captures, with the number of results of each
  kind, type of file, collection, project, platform, author and year, a period and three orders. A
  result opens where it belongs: a message in the feed, a post in the blog, a file in its folder, a
  page in the copy of the site. The index follows the captures while the interface is open.
- **Search in the text of documents** (FR-SRCH-02, ADR-0046): saved PDF, DOCX, ODT, TXT and Markdown files
  are found by what is in them, in the interface, in `maruvan search` and by agents. A result in a PDF
  names the page, and the interface opens it there. A new file is found by its name at once and by
  its text when it is read: during a search, by `maruvan reindex`, or while `maruvan serve` runs.
  Documents are read in a process of their own with limits of time and memory. The MCP tool
  `get_entity` reads one with `part: document`. Scans have no text. New dependency: `pypdf`.
- **Documents of websites** (FR-SRCH-02, FR-SRCH-05, ADR-0047): the PDF, office, book and text files that
  `web.site.http` saved are entities of the kind `file` now. The search finds them by name, and PDF, DOCX,
  ODT, TXT and Markdown by their text; in the interface a site has them in the folders that their
  addresses name, and a found PDF opens at its page. The content stays in the WARC files only. Websites saved by an earlier version get their
  documents with `maruvan normalize --all`, without a request to the sites.
- Files of the other strategies that are only in WARC (`payload_policy: warc-only`) are found by their
  text, shown and downloaded as all others.
- **`Ctrl/Cmd+K`** on any screen: paste a link to save it, type words to find them, or open a project
  by its title (FR-UI-12).
- `maruvan search` and the MCP tool `search`: the fields `author:`, `site:` and `type:` in a query
  (FR-SRCH-07), the filters `--platform`, `--since` and `--until`, `--sort` by date, and `--facets`,
  which counts the results (FR-SRCH-04).
- **The interface in Armenian, French and German** (FR-UI-06, ADR-0048), next to English and Russian: the
  pages of `maruvan serve`, the texts of the strategies, the plain view of a capture and `maruvan view`.
  The language is chosen at the top of the page or by the `language` of the settings file; without
  it, the locale of the computer decides, also for the choice card and the pros and cons in
  the terminal. Armenian numbers and dates are right in Chrome and Edge too, which have no data for
  them.
- The list of pages in `maruvan view` and in the interface shows the thumbnails of a browser recording
  (`web.page.browser`, FR-VIEW-12).
- The question before a job is cancelled names the size of what is saved so far (FR-UI-13).
- Saved text and files stay away from the interface (NFR-SEC-02): the text comes as data and never
  as HTML, and media come from an address of their own, on which nothing runs. A file that
  can run on the computer carries a warning (FR-VIEW-33).

### Changed

- The search index has a new format. The first search after the update builds it again, which
  takes a while in a large storage; the captures are not changed.

### Fixed

- After a sleep of the computer, a job whose process went on was `interrupted` for good, although its
  capture was finished, and a job of the queue could be started a second time. The job stays with its
  process now (FR-JOB-13).
- **Stop and move to the trash** in the interface left the partial capture of a paused or waiting job
  in the project. It goes to the trash now, as with `maruvan jobs cancel --discard` (FR-JOB-14).
- The main buttons of the interface, such as **Recognize**, lost their colour under the pointer: white
  words on almost white, or dark on dark.
- The Russian interface ended the text about a limit of time with two full stops.
- `maruvan detect` did not know the links of Yandex 360 (`https://disk.360.yandex.ru/d/…`) and
  offered to save the web page: they are links of Yandex Disk now, for `cloud.yandex_disk.public`.
- `cloud.yandex_disk.public` could not download from a link of `yadi.sk` or of a Yandex Disk domain
  other than `.ru` and `.com`, because ydiskarc refuses them. It gets the same link on
  `disk.yandex.ru`; the capture keeps the address that you gave.
- `maruvan tools install ydiskarc` made an environment where ydiskarc 1.1.0 could not download:
  `No module named 'tqdm'`, a package it needs and does not declare. It is installed with
  ydiskarc now, and the same command repairs an environment without it.
- Two processes that opened a new storage at the same moment, such as `maruvan worker` and a command,
  could get `database is locked` at once: one of them then had no search or did not record its
  job.
- `web.site.http` kept a processor core busy with links it knew: every link of every page, menus
  included, went through all ignore patterns again. A link that the crawl knows is not checked again,
  and a new one takes a fifth of the time. What is saved and what is skipped stays the same.
- `maruvan view`: a link that opens in another frame of a saved site, such as from a table of
  contents to the text beside it, did nothing. It opens in that frame now, and a link to a new
  window opens in place of the page (FR-VIEW-10).
- `maruvan view`: for a page with a query that is not in the capture, another page of the same
  script was shown without a word. "Archived Page Not Found" is shown now with the address of the
  link; a query that differs only in tracking or session parameters still opens the saved page
  (FR-VIEW-10).
- `maruvan view`: in a large saved site, a frame, a picture or a script whose address has a query
  could show the content of another address of the same script until it was opened again, such as
  the contents of another dictionary, although the right one is in the capture (FR-VIEW-10).
- `maruvan view`: a link in a frame that a script of the site opens in a new window did nothing. It
  opens in place of the page now, or in the frame that the script names (FR-VIEW-10).
- `maruvan view`: a link to a place in another text, such as `book.html#verse-33`, opens at that
  place also when the page consists of frames, and when a script of the site turns the place into
  a query that is not in the capture (FR-VIEW-10).
- `maruvan view`: in pages of an encoding other than UTF-8, such as windows-1251, links lost their
  letters: a link to a place with a Russian name, a footnote included, did not find it, and a
  query with a word that is not in the capture could open the page of another word (FR-VIEW-10).

## [0.3.0] - 2026-12-24

An interface in the browser of your own computer: from a link to a capture that you can open,
without commands.

### Added

- **`maruvan view`** (FR-EXP-11, ADR-0038): opens a capture in the browser, on this computer,
  without a network and without an export. A saved website is replayed as a site by
  ReplayWeb.page, straight from the files of the package, so that a site of 100,000 pages opens
  at once; a list of its pages has a search by address and title. A link to `https` opens the page
  saved under `http`, and the other way round. Any other capture opens as the
  static HTML view, page by page. Saved pages run on an address of their own, in a frame that
  cannot leave the page, and cannot ask other hosts (NFR-SEC-02, AC-21).
- **`maruvan-replay`**, a fifth package, holds ReplayWeb.page 2.5.8 as its authors publish it,
  under AGPL-3.0-or-later. The extra `maruvan[view]` installs it; the other packages stay under
  MIT OR Apache-2.0 and do not need it.
- **`maruvan serve`** (FR-UI-05, FR-PRJ-07, ADR-0039): the server of the interface, on this
  computer only. It recognizes links, saves projects, runs the queue as `maruvan worker` does,
  tells live what happens to every job of the storage, and opens captures on an address of
  their own. Every request needs a token of the run, never a cookie.
- **The interface in the browser** (FR-UI-02 to FR-UI-10, FR-VIEW-01 to FR-VIEW-04, ADR-0040):
  the pages that `maruvan serve` opens. Paste a link, choose what to save and how, follow the
  capture and open it with its source switched off (AC-23). Four screens: Save, Jobs, Library and
  the project with its captures, checksums and citation. English and Russian, a light and a dark
  theme, the whole way from the keyboard (WCAG 2.1 AA), no requests to other hosts.
- A capture that stopped at a limit goes on from the page of the job with a higher limit, which is
  written into the project (FR-JOB-16).
- `language` and `theme` in the settings file, written by the interface (FR-UI-06, FR-UI-07).
- A **log file** of `maruvan serve` (NFR-MAINT-07): JSON Lines with levels in the log folder of
  the user, rotated at 1 MB, with the jobs, warnings and errors of the server and without
  requests or secrets. A message about an unexpected error names it.
- **The sources of a text** (FR-AGT-09): the skill saves the addresses a text refers to as one
  collection and gives each its capture and its citation line. `maruvan project new
  --from-file LIST --scope page` saves only what is at each address, never the site around it,
  and `maruvan cite --collection NAME` cites every project of a collection.

### Changed

- The static view that `maruvan view` and the interface show is in the language of the user and
  tells local time (NFR-I18N-03). An exported view stays in English and in UTC.
- `--scope page` of `maruvan project new` takes the home page of a site, a file and a post too,
  where it said that nothing matched.
- A drafted title and description name every type of resource in words, never by its identifier.
- `maruvan jobs pause` and `maruvan jobs cancel` reach a running capture within about 2 seconds
  instead of 10, and the progress of a job in the catalog is at most a second old.
- A project is in the catalog from the start of its first capture, not from its end.
- The plugin marketplace serves the Claude Code plugin from the tag of the last release, not
  from `main`, so an installed plugin fits the Maruvan of PyPI (ADR-0029).

## [0.2.0] - 2026-12-23

Agents and the archive: an MCP server and a Claude Code plugin, a job queue, search, secrets in
the OS keyring, a trash, checks and moves of the archive.

### Added

- **Classes of errors** (FR-JOB-15): the result of `maruvan run --json`, the `finished` event and
  the job name the class of an error in `error_class`, such as `blocked`, `access` or `quota`,
  because one exit code covers several causes. A used-up quota of a Google Drive API key is
  `quota`: the run stops with exit code 7 and goes on from there when the quota is back.
- **Rebuilding entities** (FR-ENT-03, FR-ENT-07, ADR-0036): `maruvan normalize` builds the
  entities of finished captures again from their raw files, without a request, so captures
  made by an older version gain from a better reading of pages, messages and posts. The
  package stays as it is; entities that differ are kept in `normalized/` of the storage under
  their old ids, and search, the exports, annotations and the MCP server use them.
  `--dry-run` says what would change. It works for every built-in strategy; plugins add their
  own normalizers through the new entry point group `maruvan.normalizers`, and
  `maruvan plugins list` shows them. Packages of `web.page.browser`, `import.google.takeout`
  and `import.mail` now keep in `data/raw/` what only the capture knew: the text on the
  screen, and the places of files and messages in their source.
- **Cookies of a login** (FR-AUTH-12, ADR-0035): `maruvan auth add cookies --file cookies.txt
  --host HOST` takes the cookies of the named sites from a file that a browser extension
  exported, and a project lists them as `cookies:NAME`. `web.site.http`, `file.http` and the
  wiki strategies then see what the account sees. The cookies, and those the sites set during
  the capture, go only to the named sites, are masked in WARC and never get into a package. A
  crawl with them does not open links that log out: they are in `skipped.tsv` with the reason
  `logout`.
- **Secrets in the OS keyring** (FR-AUTH-02, ADR-0034): `maruvan auth add` asks for an
  application password or an API key at the terminal and keeps it in the macOS Keychain, the
  Windows Credential Manager or the Secret Service of a Linux desktop, so runs, `maruvan
  worker` and the MCP server need no variables. `MARUVAN_CRED_<NAME>` works as before and wins
  over the keyring. `--secret-stdin` takes the secret from a password manager, `--no-keyring`
  keeps it out, `auth list` shows where it is, and `auth logout` deletes it. A saved secret does
  not follow to a new site without the user's yes in the terminal. New dependency: `keyring`.
- **A recommendation by criteria** (FR-STR-04): strategies are rated by completeness, access,
  reliability and speed, and the score comes from these. `maruvan detect --json` shows the
  `rating` and lists the strategies of a candidate from the best one. What is not installed on
  this computer lowers the score, an account lowers it more. Plugins that give only a `score`
  work as before.
- **Pros and cons in English and Russian** (FR-STR-15): every built-in strategy has them in its
  metadata, `maruvan describe --json` and the strategy reference list them, and `detect`, the
  choice card of `project new` and the MCP tools show them in the language of the locale, named
  in the new field `language`. Before, they were in one language, English or Russian depending
  on the strategy.
- **Requests and time before a project exists** (FR-STR-16): `detect` and the choice card
  estimate them for each strategy from the numbers detection already has, such as the posts of
  a WordPress site, the pages of a MediaWiki or the size of a file. The time is rough, and what
  is unknown is left out.
- **A storage of your choice** (FR-STO-14): `maruvan storage use DIR` keeps projects and
  captures in another folder from now on, through the new settings file
  `~/.config/maruvan/config.yaml`; `--storage` and `MARUVAN_STORAGE` still win.
  `maruvan storage show` tells which folder is in use and why, and `maruvan storage move DIR`
  moves the storage: by renaming on one disk, by a copy checked with SHA-256 to another. The
  first `run`, `import` or `project import` of a user in a terminal asks for the folder.
- **Captures wait for a disconnected disk** (FR-STO-14): when the storage of the setting is not
  there, commands stop with exit code 8 instead of making a new one in its place. A capture
  whose disk goes away stops with exit code 8 and can go on later, `maruvan worker` waits for
  the disk and puts its jobs back into the queue, and the MCP tools answer with exit code 8
  until the disk is back.
- **Annotations** (FR-STO-15): `maruvan annotations add` writes a remark, with tags and an
  author if you give them, to a project, a capture or an entity; `list`, `edit`, `delete` and
  `export` do the rest, and `captures show` prints those of a capture. They are kept in the
  catalog, never in a package, and stay after `reindex` and after their capture is deleted. The
  daily backup of the catalog covers them. The exported file follows the new schema
  `annotations`.
- **Finished packages are read-only** (FR-STO-15): when a capture is finished or imported, its
  files lose the write permission where the file system has one. The folders stay writable, so
  the trash, renaming and deletion work as before. Captures made earlier stay as they are.
- **Integrity checks on a schedule** (FR-STO-16): `maruvan verify --due` checks the captures
  that were not checked for 30 days (`--max-age`), as a job of kind `verify` that can be
  stopped and goes on the next time. `maruvan worker` starts it when it starts and once a day,
  at a low priority; `--verify-every DAYS` changes the interval, `0` turns it off. **The first
  check reads every capture older than 30 days**, which takes a while on a big storage. The
  catalog keeps the last check of each capture. `maruvan run`, `jobs` and `worker` warn about
  damaged captures until a check passes, `captures list` and the MCP tool `list_captures` show
  the last check, and `maruvan verify --damaged` checks the damaged ones again. A file the disk
  cannot read is reported as `unreadable` instead of ending the command, `--all` finds
  captures that lost their `maruvan.json`, and a storage that disappears during a scheduled
  check is an error (exit code 8), not damage.
- **`--strategy` in `maruvan auth add` and `auth login`** (FR-AUTH-11) keeps a credential of any
  kind to the named strategies. `auth list` and `auth logout` know application passwords and
  API keys: their sites and the variable with the secret, never its value.
- **`maruvan import`** (FR-IMP-06) brings captures of another computer into the storage: the
  BagIt ZIP files of `maruvan export --format bagit`, capture folders copied as they are, or
  folders with them. A capture goes into the project with the same id, or a project is made
  from the package; one that is there already is skipped. Every checksum is verified before
  the capture appears in the storage, and links, paths that lead out of the package and
  damaged files are refused (exit code 5).
- **Daily backups of the catalog** (NFR-REL-02): the first open of a catalog with jobs on
  each day (UTC) copies `maruvan.db` with the backup API of SQLite to
  `<storage>/backups/maruvan-YYYYMMDD.db`, and the 7 newest copies stay. A copy is kept only
  after an integrity check, so a damaged catalog does not push out the good ones. A catalog
  found damaged is now restored from the newest good backup instead of starting empty;
  jobs that were queued or running in it become `interrupted`, so no worker runs them twice.
- **Progress at least every 2 seconds** (FR-STR-17): while a capture runs and its strategy
  reports nothing (a big file, a slow tool, a long API call), the runner repeats the last
  progress event every 2 seconds with `data.repeat`, so the progress line, the job record
  and agents see the capture still running; a `wait` and the state `waiting` stay quiet.
- **The `limits` section for every strategy** (FR-JOB-16): `limits.max_items`,
  `max_bytes` and `max_duration` become the matching options of the strategy (`max_pages`,
  `max_files` or `max_messages`; `max_total_bytes` or `max_bytes`; `max_duration`),
  replacing their defaults; when `strategy.options` sets one too, the stricter value
  applies. A limit the strategy has no option for is reported by validation instead of
  the old "not applied" warning. A capture stopped by a limit ends `partial` and its job
  waits as `awaiting_input` (a new state) with the limit in its message;
  `jobs resume` queues it again after the limit is raised, and `jobs cancel` ends it. The
  result of `run --json` has `stopped_by_limit`.
- **Installing external tools** (FR-TOOL-03, FR-TOOL-09): `maruvan tools install NAME...`
  puts a Python tool (wparc, ydiskarc) into an environment of its own in the managed tools
  folder, `<tools>/<name>/<version>/`, made by uv from the pinned version, so Maruvan finds
  it there first. Nothing is installed without the user's yes: a terminal asks after naming
  the version, folder and approximate size; without a terminal it needs `--yes` (exit code
  2). `maruvan tools update` installs the pinned version and removes older versions Maruvan
  installed. Tools of the operating system such as readpst are refused with their install
  hint; `tools status --json` and `describe` mark tools as `installable`. `MARUVAN_UV`
  names the uv executable.
- **Pause and resume of jobs** (FR-JOB-14): `maruvan jobs pause JOB_ID` pauses a queued job
  at once and stops a running one at its next heartbeat, as on Ctrl+C, keeping its
  resumable state; the job is `paused` (a new state) and no worker takes it. `maruvan jobs
  resume JOB_ID` queues it again for `maruvan worker`, which continues the capture.
  `maruvan jobs cancel --discard` moves the partial capture of the run to the trash instead
  of keeping it, and a paused job can be cancelled too. The catalog gets the column
  `stop_mode` (migration 0003).
- **Renaming projects** (FR-PRJ-12): `maruvan project rename NAME NEW_NAME [--file PATH]`
  moves the project folder to its new name under the lock of the project and writes the
  name into the stored copy (and your file with `--file`); the id, the captures, the jobs
  of the catalog and items of the trash follow. The collection remembers the old name in
  `renamed.json`: a file that still has it stops with exit code 6 and the new name instead
  of making an empty project; `maruvan run --force` makes a new project of the old name.
- **Trash** (FR-STO-09): `maruvan captures delete` (capture ids or folders, finished or
  interrupted) and `maruvan project delete` move packages as they are to
  `<storage>/trash/`, with a record of where each was, when and how large; a project that
  runs is refused (exit code 6), and the catalog follows. `maruvan trash list` shows the
  items and which have been kept for 30 days, `trash restore` moves them back (exit code 6
  when the place is taken again), and only `trash empty [ITEM...] [--expired]` deletes for
  good, after a confirmation of the count and the size; without a terminal it needs
  `--yes`.
- **Plugin API versions and permissions** (FR-PLG-02, FR-PLG-03, FR-PLG-04): the plugin
  API is 0.2; a plugin names the version it is written for in `plugin_api` (0.1 when it
  does not), and one for an API this release does not support, or one that fails to
  load, is disabled with the reason. Strategies declare `permissions` (`network`,
  `browser`, `docker`, `credentials:KIND`); a project that lists credentials of a kind
  its strategy does not declare is refused with exit code 2, and `ctx.credentials` refuses
  them too. `maruvan plugins list` shows every plugin with its package, version, author,
  license, address, plugin API and permissions; `describe` adds `plugin_api_oldest`,
  `disabled_plugins` and, per strategy, `plugin_api`, `permissions` and `distribution`;
  the strategy reference lists the permissions.
- **One rate per host for all of Maruvan** (FR-NET-15): the turns of requests to each host
  live in `pacing.sqlite` in the user cache, shared by every Maruvan process of the
  computer, so captures that run at the same time (workers of the queue, MCP servers,
  terminals) take turns for a host instead of adding up their rates of
  `network.per_host_rps` and `Crawl-delay`. `MARUVAN_PACING_FILE` names another file; when
  the file cannot be used, Maruvan warns and each process paces itself. External tools
  keep their own rate.
- **`maruvan cite`** (FR-CLI-10): citation lines for one or more captures, with the source
  address, the capture date, the capture id and the SHA-256 of `maruvan.json`. Formats:
  `text` (one line per capture), `bibtex` (`@misc` entries keyed by the capture id) and
  `csl-json` (one array for reference managers); `--json` gives all three with the fields.
- **Secret headers** (FR-REC-05): `network.mask_headers` lists more request and response
  headers to mask in WARC (requests, responses, metadata records of files), in the
  `warcinfo` list of request headers, and in the masked headers of `warcinfo` and the
  manifest. A listed header set in `network.headers` must take its value from `${VAR}`
  without a default, and a capture that sends one masks cookies under
  `mask_cookies: auto`. The field needs project format 1.2, which this release reads.
- **Strategy choice in the terminal** (FR-CLI-12): when several strategies apply and
  neither `--strategy` nor a policy picks one, `maruvan project new` in a terminal shows a
  choice card (the resource, its size, each strategy with pros, cons, warnings, needs and
  estimate) and asks; Enter takes the recommended one. With `--from-file` it asks for each
  such link, and `s` skips one. `--policy ask` asks too. Without a terminal or with
  `--json`, the command still stops with exit code 2 and the list (FR-CLI-02).
- **Detection on the network of the capture** (FR-DET-17): `maruvan detect --proxy URL`
  and `maruvan project new --proxy URL` detect through an HTTP, HTTPS or SOCKS5 proxy; the
  result has `proxy: configured`, and `project new` writes the proxy into `network.proxy`,
  as `${MARUVAN_PROXY}` for a URL with a password. Detection keeps the per-host rate of a
  capture (the first 4 requests at once, then `per_host_rps`, shared by the links of a
  list) and does not ask a host again before its `Retry-After`; it no longer waits up to
  10 minutes for one. A project without `strategy.id` is detected with its own proxy,
  User-Agent, CA bundle, headers and addresses.
- **Redirects are matched again** (FR-DET-18): a link that leads to a platform, such as a
  short link to `t.me`, is detected there; the text output shows where a link leads.
- **Merged candidates** (FR-DET-19): the same candidate from several detectors keeps the
  highest confidence and the evidence of all of them.
- **Free disk space** (FR-JOB-09): every capture keeps a reserve free on the disk of its
  package, the larger of 5 GB and 5% of the disk. The dry run warns when its estimate in
  bytes does not fit above the reserve. A capture does not start below it, and pauses when
  the disk runs low (before requests, while a large file arrives, before an external
  tool): a `wait` event and the state `waiting`, a check every 30 seconds, and it goes on
  once there is space. `MARUVAN_MIN_FREE_SPACE` sets another reserve, `0` turns the check
  off.
- **Job log in the package** (FR-JOB-10): every capture keeps the events of its runs in
  `data/logs/maruvan.jsonl` (role `log` in the manifest), from before the package opens up
  to its sealing. `debug` messages are left out, progress is kept once every 10 seconds per
  phase plus the last one, URL secrets are masked and the capture and home folders become
  `<capture>` and `~`. A partial capture kept for a resume gets the error that stopped it,
  and the next run appends to the same log.
- The hash of a **Telegram invite link** (`t.me/+…`, `t.me/joinchat/…`) is masked like a
  secret URL parameter: in events, the job log, the manifest, the README and the project
  copy of a package (FR-REC-02). It was shown in the run's events and tag files before.
- **MCP server** `maruvan mcp` for AI agents, over stdio, with the new `mcp` extra
  ([ADR-0028](docs/adr/0028-mcp-server.md), FR-AGT-20…25). Its tools describe the
  installation, detect links, create and validate projects, make dry runs, run captures as
  jobs, report their progress, cancel them, verify captures and export them into the
  storage. A capture starts only after a dry run of the same, unchanged project and the
  user's confirmation through the client (elicitation); a client without elicitation
  cannot start a capture above the size threshold. `--read-only` keeps only the tools that
  read. Content from resources is returned under `untrusted`. The question to the user
  lists the size limits of the strategy. See [MCP server](docs/reference/mcp.md).
- **Claude Code plugin** `maruvan` ([ADR-0029](docs/adr/0029-claude-code-plugin.md),
  FR-AGT-30): the agent skill, the MCP server and the commands `/maruvan:archive URL` (from
  the link to a verified capture and a summary with its path, the user confirming the
  download in the server's question) and `/maruvan:archive-status`. It needs Maruvan 0.2
  with the `mcp` extra. Install it in Claude Code with
  `/plugin marketplace add maruvan/maruvan` and `/plugin install maruvan@maruvan`. See
  [the plugin README](integrations/agent/plugin/README.md).
- **Skill archive for Claude.ai and the Claude API**
  ([ADR-0031](docs/adr/0031-skill-archive.md), FR-AGT-31):
  `uv run python scripts/build_skill_archive.py` builds `build/maruvan-skill-VERSION.zip`
  with the skill folder at its root and the short description of
  `metadata.short-description`, which Claude.ai needs (up to 200 characters). The same
  bytes for the same files. The skill gained `references/sandbox.md`: in a hosted sandbox
  such as Claude.ai or Claude Managed Agents, Claude installs Maruvan there, keeps captures
  small enough to download, says when the sandbox cannot reach a site, and hands over the
  exported file. See [AI agents](docs/guides/ai-agents.md#claudeai).
- `maruvan mcp --transport http`: the MCP server on a loopback address (`--host`, `--port`,
  6786 by default), for clients that share one server; its captures go on between client
  sessions (FR-AGT-20). Every request needs the random token of the run, kept in a file
  only the user can read (`--token-file`) and removed on stop; `Host` and `Origin` are
  checked against DNS rebinding and web pages. `--print-headers` prints the header for the
  `headersHelper` of Claude Code. See [MCP over HTTP](docs/reference/mcp.md#over-http).
- **Catalog** of the storage, `maruvan.db` ([ADR-0032](docs/adr/0032-catalog-and-jobs.md),
  FR-JOB-01, FR-JOB-02, FR-JOB-05, FR-JOB-13, FR-STO-08): SQLite through SQLAlchemy 2 with
  Alembic migrations, holding projects, captures and jobs. Every `maruvan run` that
  registers its project is a job with a lease and a heartbeat; its state changes,
  warnings, errors and sampled progress are kept, secret URL parameters masked. The new
  commands `maruvan jobs list`, `maruvan jobs show` and `maruvan jobs cancel` (which stops
  a run from another process at its next heartbeat, as Ctrl+C would). A job whose process
  died becomes `interrupted`. `maruvan reindex` builds the projects and captures of the
  catalog again (`--search-only` skips it). Captures started by the MCP server are jobs
  under the same id. A catalog that cannot be used never stops a capture. New runtime
  dependencies: SQLAlchemy and Alembic (MIT), with Mako (MIT) and MarkupSafe (BSD-3-Clause).
- **Job queue** on the catalog ([ADR-0032](docs/adr/0032-catalog-and-jobs.md), item 9;
  FR-JOB-01, FR-JOB-03, FR-JOB-04, FR-JOB-07, FR-JOB-13): `maruvan run --queue
  [--priority N]` checks and registers a project and queues it; `maruvan worker
  [--workers N] [--exit-when-idle]` runs the queue, each job as a `maruvan run` process, at
  most N at a time over all workers of the storage and one job of a project at a time. A
  queued job whose worker and run died goes back to the queue, at most three starts in all;
  a stopped worker puts its jobs back. `maruvan jobs cancel` cancels a queued job at once,
  `maruvan jobs watch` follows a job until it ends. `run --json` documents carry `job_id`.
  The catalog gets migration `0002` (the job columns `origin` and `options_json`).
- The MCP server keeps its jobs in the catalog ([ADR-0032](docs/adr/0032-catalog-and-jobs.md),
  item 10; FR-JOB-01, FR-JOB-03): `run_project` checks, registers and queues the capture as
  a job of origin `mcp` that the server runs itself, under the `--max-jobs` limit it shares
  with `maruvan worker`; a capture over the limit waits as `queued` instead of being
  refused. `job_status` and `list_jobs` read the catalog: they show every job of the
  storage, also those of a terminal, and outlive the server; `cancel_job` reaches jobs of
  other processes through the catalog. A queued capture of a killed server ends as
  `interrupted` when its lease runs out.
- MCP tool `list_jobs`: the jobs, the newest first, in pages that do not shift while jobs
  start and end.
- `maruvan mcp --require-elicitation`: the server starts a capture only after the user's
  answer to its own question and refuses clients without elicitation. The plugin starts
  the server so.
- `maruvan run --dry-run` lists the size limits of the strategy in `plan.limits`:
  `max_pages`, `max_bytes`, `max_duration` and the others that are set (FR-JOB-08).
- MIT-0 is added to the license allow-list: `cffi`, a dependency of the MCP SDK, uses it.
- **Search** within the captures ([ADR-0030](docs/adr/0030-search-index-fts5.md),
  FR-SRCH-01, FR-SRCH-03): `maruvan search QUERY` finds posts, messages, pages, files and
  mail among the normalized entities of the storage, with `--project`, `--collection`,
  `--kind` and `--capture` filters and pages (`--limit`, `--cursor`). Russian and English
  word forms match each other (Snowball stems), letter case and ё/е do not matter;
  `"phrases"`, `-word`, `OR` and `prefix*` work. One result per entity, from its latest
  matching capture, with a snippet; the next pages read the index of the first one. The index is a SQLite database in the `search/` folder
  of the storage that every search brings up to date with the finished captures
  (FR-SRCH-06); a damaged index is built again, and a storage that cannot be written
  keeps its index in the user cache. New runtime dependency: `snowballstemmer`
  (BSD-3-Clause).
- `maruvan reindex [--search-only]` (FR-SRCH-06, FR-STO-08): builds the search index of
  the storage again from every finished capture, in place and in one transaction:
  searches meanwhile read the old index until the new one is complete, an interrupted
  rebuild leaves the old index, and the next pages of a search made before it are refused.
  It needs free disk space of about the size of the index. Exit code 3 when some
  captures could not be read, 6 when another process holds the index, 1 when the disk is
  full (the index is left as it was).
- MCP tools `search` and `get_entity` (FR-AGT-21, FR-AGT-24): the search of
  `maruvan search`, and one entity read from its package, its text, HTML or `extra` in
  pieces of up to 50,000 characters, cut to fit the size limit of a result. Links,
  native ids, titles, authors, file names, snippets and content are under `untrusted`,
  and so are dates and languages that do not have their usual form.
- `/maruvan:archive-search QUERY` in the Claude Code plugin (FR-AGT-30): searches the
  captures with the `search` tool and reads a result with `get_entity`. It may call only
  tools that read.

### Changed

- **The memory of a crawl does not grow with the site** (NFR-PERF-06): `web.site.http` takes
  about 100 MB for a million URLs, to the end of the capture. Before, it held the index, the
  pages and their texts in memory to finish the capture, 900 MB for 100,000 pages, and all
  start URLs of a `seeds_file`. The log names the first ten start URLs, not all of them.
- **A site that refuses a capture is a block** (FR-JOB-15): HTTP 403 without a reason and 451
  end a run with exit code 7 and suggest a proxy. Before, a crawl saved the "access denied" page
  as a complete capture, or said that `robots.txt` forbids the site, and `file.http` ended with
  code 4 or 1. A crawl that a site starts to refuse halfway stops, keeps its queue and goes on
  with the same command, later or through a proxy. 401, a refused login and a right the source
  says is missing are still exit code 4.
- **Application passwords and API keys go only to the sites the user named** (FR-AUTH-11,
  ADR-0033). **Action needed once for each secret after the update**, or runs that use it exit
  with code 4 and print the command: `maruvan auth add app_password --label NAME --host HOST`,
  for a Google key `maruvan auth add api_key --label NAME --host www.googleapis.com`. Before,
  a project file of somebody else could name `app_password:NAME` and a site of its own, and
  got the login. Such a secret is also not sent with `network.tls_verify: false` or with a
  `network.ca_bundle` inside the storage; a browser profile is not used when the project turns
  the certificate check off and sends its requests through a proxy or to fixed addresses; and
  `${MARUVAN_CRED_…}` and `${MARUVAN_TG_…}` in a project file are errors.
- `maruvan auth add client_cert` keeps the passphrase of an encrypted key that you type in the
  OS keyring (FR-AUTH-02). Before, it only checked the key with it; `--no-keyring` does that.

### Fixed

- `maruvan` starts after an install without extras. Typer no longer brings Click along, which
  Maruvan imports, so every command ended with `No module named 'click'`. Everything Maruvan
  imports is now a declared dependency.
- The option `api_key: api_key:NAME` of `cloud.gdrive.public` works as documented. The project
  check took the reference for a secret and refused it, so a project with two API keys could not
  name one. Only a reference listed in `credentials` is accepted.
- A capture that was killed while it computed the checksums of its package is closed by the next
  run, without a request to the source, whatever the strategy. Before, the run threw the
  finished capture aside as `.abandoned` and downloaded everything again (AC-04).
- A crawl that was killed right after it saved a page lists the page once when it is resumed.
  Before, the page could be twice in the index, in `pages.jsonl` and among the entities (AC-04).
- A capture that was killed before its folder got the final name is not taken for a finished
  one by `export`, `verify`, `captures` and the catalog.
- A capture made with `--no-register` keeps its project id when it is resumed. The entities saved
  before the interruption named another project than the manifest.
- A crawl that was stopped while it queued its start URLs and sitemaps queues the rest of them
  when it is resumed. Before, it left them out without a word (FR-JOB-06).
- A resumed capture keeps the role and the MIME type of the files saved before it was
  interrupted. The manifest listed them as `raw` without a type (FR-JOB-06).
- A site that sets a cookie with letters outside ASCII, such as `city=Москва`, no longer stops
  a capture with `UnicodeEncodeError` at the next request.
- Captures on a disk formatted as ExFAT, on macOS: the files `._NAME` that macOS adds beside
  each file no longer get into new packages and exports, `maruvan verify` does not report
  them as damage, and `maruvan trash empty` deletes such folders whole.

## [0.1.2] - 2026-12-07

A fix of the agent skill. The skill is copied from `integrations/agent/skill/` of the
repository at the release tag; the packages on PyPI differ from 0.1.1 only in the version,
which the skill compares with its own.

### Fixed

- **Agent skill: a crawl stopped by a cap is not continued.** The skill said that exit
  code 3 resumes with the same command and that a changed project file needs `--force`.
  It now says what the tool does: a crawl stopped by a cap is finished as `partial`, and a
  new run starts a new capture from the first page; an interrupted crawl continues only
  with the same options, otherwise it is kept as `.abandoned`. The agent chooses the caps
  for the whole job and tells the user before a change that restarts a crawl. The exit
  code table of the [machine interface](docs/reference/machine-interface.md) is corrected
  in the same way (FR-AGT-05, FR-JOB-08). The test requests gained the case
  `crawl-cap-reached` (FR-AGT-06).

## [0.1.1] - 2026-12-06

The first release published on PyPI. Version 0.1.0 was prepared but never published; 0.1.1
has everything of 0.1.0 and the changes below, which make crawls of large and unstable
sites more useful. The scope and the known limits of 0.1 are those of 0.1.0.

### Added

- **Sites with a broken certificate**: `maruvan detect --no-tls-verify` and
  `maruvan project new --no-tls-verify` save a site whose TLS certificate is expired,
  self-signed or issued for another name. Detection checks the certificate first and goes
  on without the check only for a site that fails it; the project gets
  `network.tls_verify: false` with a comment that says why, and the run warns and records
  it in the manifest (FR-NET-03). The detection result names the problem in `tls_problem`
  and has `tls_verify: false` when it went on without the check.

- **Content first: `goal` and `priority` of `web.site.http`.** `goal: content` saves the
  whole site but takes pages, frames and documents before images, styles, fonts and
  scripts, so a crawl stopped by a limit or an outage keeps more content; `goal: text`
  saves only pages, frames and documents, and `goal: pages` only HTML. `priority` sets the
  queue order directly: `replay` (the default, as before), `content` or a list of URL
  classes such as `[document, page]`. The class of a URL comes from its extension or the
  tag that links to it. The dry run shows the expanded rules, and the manifest records the
  goal in `coverage` (FR-CRW-18, FR-CRW-19, ADR-0027).
- **New type categories** `document`, `image`, `stylesheet`, `font` and `script` for
  `skip_types` and `accept_types` of `web.site.http` and the file strategies. A crawled URL
  without an extension is judged by its tag before the request: `<img src="/image?id=1">`
  is not requested with `skip_types: [image]`. A response sent as
  `application/octet-stream` is judged by its extension (FR-CRW-07).

### Changed

- **A site that stops answering does not end the crawl.** `web.site.http` no longer gives
  up a host that answered before after two timeouts in a row: its URLs wait with pauses
  that grow from 30 seconds to 5 minutes, without losing retries, and the crawl goes on
  when the host is back. A host silent for longer than the new option `max_host_outage`
  (default `15m`) is given up; if it is the site itself, the run ends with exit code 1 and
  keeps the `.partial` capture with its queue, so the same command continues the crawl
  later instead of starting over. A run that saves nothing new finishes the capture as
  `partial` (FR-CRW-09, FR-JOB-07).
- Detection, `project new` and `run` say why a certificate failed the check, such as
  `certificate has expired`, and how to save the site anyway. A request that fails on the
  certificate is not retried. A run without `strategy.id` detects with the project's own
  `network.tls_verify`.

## [0.1.0] - 2026-12-03

Prepared but not published on PyPI; its contents were first published in 0.1.1.

The first release: the command line tool and the agent skill
([ADR-0015](docs/adr/0015-cli-first.md)), with the scope of
[ADR-0022](docs/adr/0022-release-0-1-scope.md) and
[ADR-0023](docs/adr/0023-release-0-1-known-limits.md). The catalog database, the job queue,
search, Russian messages, the OS keyring and the installation of external tools come in
0.2; see the [roadmap](docs/roadmap.md). Known limits of 0.1, such as no pause, no trash
and per-process rate limits, are listed in ADR-0023. `telegram.channel.mtproto` is checked
against a simulated Telegram only; the check on a real account comes after the release
([ADR-0025](docs/adr/0025-telegram-live-check-after-0-1-0.md)).

### Added

- **CLI** `maruvan`: `version`, `describe`, `detect`, `project new|validate|export|import`,
  `run`, `captures list|show|queue`, `verify`, `export`, `auth login|add|list|logout`,
  `tools status`; `--json` everywhere, stable exit codes and a JSON event stream.
- **Batch mode**: `maruvan project new --from-file` creates one project per link of a TXT,
  CSV or browser bookmarks list with the `recommended`, `warc-only` or `ask` policy;
  `maruvan detect --from-file` detects a list in parallel with a limit per host;
  `maruvan run` takes a folder of project files or the name of a registered project, and a
  folder above the confirmation thresholds of `describe` needs `--yes`.
- **Integrity checks**: `maruvan verify` checks captures against their BagIt manifests;
  manifest paths are percent-encoded as RFC 8493 requires.
- **Moving projects**: `maruvan project export` and `project import` keep the project id,
  so a capture in another storage belongs to the same project.
- **Agent skill** for Claude and other agents in `integrations/agent/skill/`, released with
  the version of the CLI, with test requests for its acceptance.
- **Detection** of files, websites and pages, WordPress (with a size estimate), MediaWiki,
  DokuWiki, Confluence, XWiki, Wiki.js, Telegram channels, posts and accounts, FTP, S3
  buckets, Nextcloud and ownCloud shares, Yandex Disk and Google Drive links.
- **Project files** 1.0 and 1.1 with schema validation, environment variables and
  registration in the storage.
- **Capture packages**: BagIt 1.0 with a WACZ layout for web data, a provenance manifest,
  normalized entities, atomic finalization with every file synced to disk, and resume
  after an interruption. `file.http` continues a broken download with HTTP `Range`,
  within a run and across runs. Manifest 1.1 names the schema of each file whose format
  the MIME type does not tell, and the schema of `extra` of the entities;
  `maruvan-schemas` ships one `extra` schema per built-in strategy, and `describe` shows
  what each strategy writes in `produces` ([ADR-0024](docs/adr/0024-data-schemas.md)).
- **Strategies**: `web.site.http`, `web.page.browser`, `file.http`, `cms.wordpress.api`,
  `telegram.channel.preview`, `telegram.channel.mtproto`, `wiki.mediawiki.api`,
  `wiki.dokuwiki.api`, `wiki.confluence.api`, `wiki.xwiki.api`, `wiki.wikijs.graphql`,
  `storage.ftp`, `storage.s3.public`, `cloud.nextcloud.public`,
  `cloud.yandex_disk.public`, `cloud.gdrive.public`, `import.google.takeout`,
  `import.mail`.
- **Credentials**: browser profiles with a login, TLS client certificates, Telegram
  sessions, WordPress application passwords and API keys from the environment.
- **Network**: rate limits, `robots.txt` policy, HTTP and SOCKS5 proxies, TLS settings,
  timeouts, extra headers, host overrides, bind address, jitter, cookie masking.
- **Export**: WACZ, BagIt ZIP, JSON Lines, CSV and a static HTML view that opens without
  Maruvan; a warning about personal data before exports that may hold it.
- **External tools**: an adapter that runs `readpst`, `wparc` and `ydiskarc` as separate
  programs, checks their versions and reports them in `maruvan tools status` and
  `describe`.
- **Packaging** for PyPI: the four packages pin each other to the same version, ship
  their license files, and `maruvan` ships `THIRD_PARTY_LICENSES`; the licenses of all
  runtime dependencies are checked against the allow-list of
  [ADR-0001](docs/adr/0001-license.md) by `scripts/check_licenses.py`. See
  [releasing](docs/development/releasing.md).

[Unreleased]: https://github.com/maruvan/maruvan/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/maruvan/maruvan/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/maruvan/maruvan/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/maruvan/maruvan/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/maruvan/maruvan/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/maruvan/maruvan/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/maruvan/maruvan/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/maruvan/maruvan/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/maruvan/maruvan/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/maruvan/maruvan/releases/tag/v0.1.1
[0.1.0]: https://github.com/maruvan/maruvan/commit/0be1b8334cf17c6f8fa9ccebf9d5a7b026ff8f6c
