# The interface in the browser

[Русская версия](../ru/guides/interface.md)

Save a resource, watch the capture and open it, all in a browser window on your own computer.
New in 0.3.

The interface does the same as the commands and uses the same storage: a project made here is
a `project.yaml` that `maruvan run` can use, and a capture started in a terminal shows up here.

## Start it

```bash
maruvan serve
```

The command opens a page in your browser and works until you press Ctrl+C in the terminal.
The page needs no network and is only for this computer. The printed address is a key: do not
give it to others. Options and details: [`maruvan serve`](../reference/cli.md#maruvan-serve).

To see saved websites as they were, install Maruvan with the extra `view`:

```bash
uv tool install "maruvan[view]"
```

Without it a saved website opens as plain pages.

## Save a link

1. On **Save**, paste a link to a site, a page, a channel, a folder or a file and press
   **Recognize**. It takes a few light requests; you can cancel.
2. Choose **What to save** when the link can mean several things, such as a page or its site,
   and **How to save it**. One way is marked **Recommended**. Each way tells its strong and weak
   sides and what it will take. **Details** shows how the link was recognized. Above them, since 0.5,
   **Template** fills in a schedule and other settings at once, such as a Telegram channel every day; you see
   which. Your own ones are there too: see
   [Projects of one kind](automation-and-agents.md#projects-of-one-kind).
3. Check the limits, the title and the description. **All settings of the strategy** has the
   rest; the names there are those of the
   [strategy reference](../reference/strategies.md).
4. Press **Save**. The page of the project shows the progress, and the capture opens there when it
   is ready.

A way that needs a login or a program that is not installed cannot be chosen and says why.
Set up a login in the terminal, then save this way with the commands: see
[logins](logins-and-certificates.md).

## Save a list of links

Since 0.7 the field takes many links at once, up to 500.

1. Paste the links, one in a line, and press **Recognize** or Ctrl+Enter (Cmd+Enter on a Mac). Empty lines and
   comments that begin with `#` are left out. You can cancel: what is recognized stays.
2. The table shows what every link is and how it will be saved. **For all links** sets the way for the whole
   list: the recommended one, or only web pages and files as they are (WARC). It also takes a collection.
   In the table you can choose another way for a link, and **Settings** opens its card with the limits, the
   title and a template.
3. Look at the notes. They name a link that is saved already, a way that needs a login or a program, and a
   link that does not open. A link that is saved already is not selected: select it to make a second
   project.
4. Press **Save selected**. Maruvan makes a project for each link and puts the captures into the queue. Keep the page
   open until all projects are made; the captures go on without it.

**Recognize again** tries the links once more that did not answer. Setting another way for all links also changes
those for which you chose one yourself.

A list in a file, a CSV table and the bookmarks of a browser can be [dropped on the page](#import-files). For lists
in the terminal see [Lists of links](../reference/cli.md#lists-of-links).

## Import files

Since 0.7 you can drop files on any screen, or press **Choose files…** on **Save**.

| File | What happens |
|---|---|
| A list of links: `.txt`, a `.csv` with a column `url`, bookmarks in `.html` | Its links go into the field **Link**. Look at them, then press **Recognize** |
| A web archive of another program: `.warc`, `.warc.gz`, `.warc.xz`, `.wacz` | It becomes a project, and its capture goes into the queue |
| A package of Maruvan from `maruvan export --format bagit`: `.zip` | It is checked and goes into its project, as with [`maruvan import`](../reference/cli.md#maruvan-import) |

Web archives and packages wait in a list until you press **Import**. Several web archives make a project each. Choose
**One project for all files** when they are parts of one crawl.

A page cannot know where a file is on your disk, so Maruvan copies it into the storage first. Keep the page open until
the files are copied. An import needs about twice the size of the files for a while: the page says when there is not
enough space. Maruvan deletes its copy when the capture is finished, and never touches your own file. An interrupted
capture keeps the copy and goes on from it.

A project made from a dropped file cannot be saved again, because its file is gone: drop the file once more to import
it again.

Folders, large archives and the exports of other programs, such as Telegram Desktop or Google Takeout, go through the
terminal: see [Local imports](local-imports.md).

## Follow the jobs

**Jobs** lists what runs, what waits and what is finished, with the progress, the speed and the
journal of each job.

- **Pause** stops a capture and keeps what was saved. **Continue** goes on from there.
- **Cancel** asks what to do with the part that was saved, and names its size (since 0.4): keep
  it for the next capture or move it to the trash.
  [`maruvan trash`](../reference/cli.md#maruvan-trash-restore) gives it back.
- **Needs your attention** has the jobs that wait for you. A capture that stopped at a limit can
  go on: enter a higher limit and press **Raise and continue**. The new limit is written into the
  project.

You can close the browser while something is being saved; the captures go on as long as the
command runs. After Ctrl+C the unfinished jobs wait in the queue for the next `maruvan serve`.

## Save by a schedule

Since 0.5 a project can be saved again by itself.

1. Open the project and press **Save by a schedule** under its title.
2. Choose how often, or **by cron** for exact times. When the source allows it, choose to save only what
   changed. **Start only in these hours** keeps the captures to the night, for example.
3. Press **Save the schedule**. The next run is named beside it.

**Monitoring** lists all projects with a schedule, the next one first. **Pause** stops a schedule for a time,
**Continue** starts it again. A project that cannot run says why, and so does a run that was skipped.

Maruvan saves by a schedule only while it is running: `maruvan serve`, or
[`maruvan worker`](../reference/cli.md#maruvan-worker) without the interface. What was missed while the
computer was off is saved once. More about the rules:
[Run on a schedule](automation-and-agents.md#run-on-a-schedule).

## See what happened

Since 0.5 the page **Monitoring** begins with what happened while you did not look, the newest first: how
much is new, changed and gone in a project, scheduled runs that failed or wait for you, damaged captures. The
number in the menu says how many you have not read.

- The name of the project opens what changed, the failed job or the damaged capture, and marks the entry as read.
  **Mark as read** does it without opening.
- What a project tells is under its title: **Change the notifications**. Choose new, changed and gone things,
  from how many on, and leave out small changes of a text: with 20%, a corrected typo is not told, a
  rewritten page is.
- A project with a schedule tells of every change until you choose otherwise. For a project without a schedule press
  **Tell me about changes**.

Captures with changes that nobody asked to be told of are in the list too, without a mark. Maruvan sends no
messages: the list is only here and in [`maruvan notifications list`](../reference/cli.md#maruvan-notifications-list).
Notifications of the operating system are planned (0.8).

## Open what was saved

**Library** has all projects, by collection, with a search by title and address. A project has
these tabs:

- **View** opens a capture without a network: a website as a site, a channel as a
  [feed of messages](#read-a-channel), a shared folder or a storage as
  [folders and files](#look-through-files), the data of a WordPress site as
  [posts and pages](#read-a-blog), a channel of videos as [a grid of them](#watch-videos), everything
  else as plain pages. Choose an older capture or another form above it. Since 0.5 what is open stays open in the other capture, and marks say
  [what became of it](#see-earlier-versions-and-what-is-gone).
- **Captures** lists all captures with their dates, contents, sizes and the last check, and since 0.5
  with how many things changed since the capture before. Above the list you choose
  [which ones stay](#keep-only-some-captures).
- **Changes** (since 0.5) lists [what is different](#see-what-changed) between two captures.
- **Capture files** has everything that is [on the disk](#see-what-is-on-the-disk).
- **Details** tells where a capture comes from, what was skipped, its checksum, a line for
  citation and the full manifest.
- **Settings** (since 0.5) [changes the project](#change-the-settings-of-a-project).

A capture made with a login and an import of a personal archive carry a warning: they may hold
personal data of other people.

## Change the settings of a project

Since 0.5 the tab **Settings** of a project changes its [project file](../reference/project-file.md) in two ways:

- **Form** has the title, the description, the limits, all settings of the strategy and the most used ones of the
  network.
- **Text of the file** has the whole `project.yaml`, to write in it what the form does not have, such as a proxy or
  credentials.

Both write the same file. The form changes only the lines of the fields that you changed: your comments, the order
and everything else stay. The next capture is made with the new settings; one that is running goes on with
the old ones.

- A file with an error is not saved. **Line 16** beside the error marks that line in the text.
- If the file was changed after you began, here or in another program, nothing is overwritten. The form shows the new
  file with your changes in it: look at it and save again. In the text, choose **Show the file as it is now** or
  **Keep my text**.
- Changes that you did not save stay while you look at the other tabs. **Discard the changes** takes them back.
- An interrupted capture goes on only with the same settings of the strategy. With others the next one may start
  from the beginning; the page says so.
- The name and the collection stay as they are, because the folder of the project depends on them. For another name there is
  [`maruvan project rename`](../reference/cli.md#maruvan-project-rename).

If you keep the project file somewhere else too, such as in a git repository, write the change there as well:
`maruvan run` with that file [stops with a conflict](../reference/project-file.md#where-project-files-live) otherwise.

## Keep only some captures

A project that is saved every day has hundreds of captures after a year. Since 0.5 it can let some of them go.
Open its tab **Captures** and choose **Keep only some**: the last ones, and one a day, a week, a month or a
year. An empty number means all of them. The form suggests the last 10, one a day for 30 days and one of every
week.

After the next capture the others go to the trash. The list marks them before, and says why others stay: a
capture with the last copy of a page that is gone, with an annotation, or one that a later capture needs. Nothing
is deleted until you run [`maruvan trash empty`](../reference/cli.md#maruvan-trash-empty) in a terminal, and
`maruvan trash restore` brings a capture back. **Keep all captures** takes the rules out.

## See what changed

New in 0.5.

Save a project again, and the tab **Changes** shows what is new, changed and gone since the capture
before. For [websites](websites.md#only-what-changed),
[WordPress](websites.md#save-only-what-changed-on-the-blog), [wikis](wikis.md#only-what-changed),
[feeds](feeds.md#save-the-feed-again) and [folders](files-and-storage.md#only-what-changed) of FTP, S3, Nextcloud, Yandex Disk and Google Drive,
**Save only what changed** does not download again what an earlier capture has; such a capture needs the ones
before it, so keep them. In **Captures**, the counts in the column **Changes** lead to the same list for every capture.

- New in 0.7: **Number of items** draws how many pages, messages, files and so on the project had at each capture, all
  together or only one kind. Point at the line to see the numbers of a capture, and click to compare it with the one before. **All
  numbers** has the same as a table.
- **Compare … with …** takes any two captures of the project, the earlier one first.
- New in 0.7: **Screenshots** has the pictures of both captures side by side, for pages recorded with
  [`web.page.browser`](websites.md#record-pages-in-a-browser-webpagebrowser). They scroll together, and a click opens one in full size. With
  several pages, the first one that looks different is open. A note says when both pictures are the same.
- The buttons under them leave only what is new, changed, gone or back, and **Kind** only pages,
  messages, files and so on. **Missing** is what disappeared together with so much else that Maruvan
  waits for the next capture before it says that it is gone.
- A changed object says what is different: the title, the content of a file with its size before and
  after, the attachments, and the words of the text. Words that are gone are struck through, new ones are
  underlined. Of a long text the list has the beginning; **Show all changes of the text** has the rest.
- The title opens the object in the capture, and what is gone in the last capture that has it.
  **Earlier version** and **Later version** open both; **Back** returns to the list.

A page that a capture did not reach is not listed as gone. When the later capture is not complete, or
does not say what it checked, a note above the list says so. What changed and changed back
between the two captures is not listed. The rules are in the
[history of a project](../reference/storage-and-environment.md#history-of-a-project), and
[`maruvan captures diff`](../reference/cli.md#maruvan-captures-diff) prints the same lists,
[`maruvan captures timeline`](../reference/cli.md#maruvan-captures-timeline) the numbers of the chart.

## See earlier versions and what is gone

New in 0.5.

When a project has more than one capture, **View** says what the other captures know of the message,
file, post or page that you see:

- **Changed (found on …)** and **Gone (found on …)** have the date of the capture that found it. When it
  happened is not known: at some time between that capture and the one before. **Missing** is what
  disappeared together with so much else that Maruvan waits for the next capture. The marks are the same in
  every capture, so an old one also says what happened later.
- **History** lists when the object came, changed, went and came back, the newest first, with the words
  that differ. **Open this version** shows it in the capture that has it. For an album the history is that
  of each of its messages.
- For a website, the marks and **History** above the site are those of the page that is open in it.
- **Gone by this capture** next to the choice of the capture lists what the source did not have any more,
  and **Missing in this capture** what it did not find. The titles open the last saved version. The
  feed and the lists themselves show only what the capture has.

Choose another capture, and the same message, file, post or page of the site opens in it. When that
capture does not have it, a note says so.

[`maruvan captures state`](../reference/cli.md#maruvan-captures-state) and
[`maruvan captures history`](../reference/cli.md#maruvan-captures-history) print the same.

## Read a channel

New in 0.4.

A capture of a Telegram channel, group or chat opens as a feed, the newest messages first. A
channel of 100,000 messages opens in a few seconds.

- **Go to a date** opens a calendar, in which only days with messages can be chosen.
- **Search in the messages** takes the same queries as
  [`maruvan search`](../reference/cli.md#maruvan-search): words, "a phrase", `-without`. It looks in
  the messages, not in the comments. **Show**, **From** and **To** leave messages with photos,
  files, links or polls, and those of a period. The first search after a new capture takes longer.
- A click on a picture opens it large; the arrow keys go through an album. Videos and voice messages
  play in place. Files are downloaded and never opened by the page, and a file that can run
  on your computer carries a warning.
- What the capture does not have says why, such as a video that was larger than the limit.
- **Comments** under a message open its discussion. A reply, and a link to another message of the
  channel, lead to that message inside the capture; the **Back** button of the browser returns.
- **Photos**, **Videos**, **Audio** and **Files** on the left are galleries of everything that was
  saved, the newest first.

Every message and comment has a link of its own: its date, or **Copy the link**. It opens the
message while this `maruvan serve` runs, because the address of the interface is a new one in
each run. For a link that others can open, take **Original**.

## Look through files

New in 0.4.

A capture of a file, a cloud folder, an FTP server, an S3 bucket or Google Takeout opens as a file
manager: the folders on the left, the way to the open folder above its list. A folder with 100,000
files opens in a few seconds. A website opens as a site; to see only its PDF, office and text files,
choose **Files** in **Show as** above the capture. They are in the folders that their addresses name.

- **Sort by** name, size, date or type, and turn the order round with **Reverse order**. **Tiles**
  shows the pictures themselves. The size of a folder is that of all saved files in it.
- **Search by name in all folders** finds files and folders whose name has all the words.
- A click opens a file. Pictures, video, audio, PDF, text, Markdown and CSV are shown in the page, a
  long text or table from its beginning; other types can be downloaded. **Previous** and **Next** go
  through the folder.
- Under the preview is everything that is known of the file: the dates and the size at the source,
  its checksums, that of the saved file, and whether they are the same. A mark in the list
  says when a checksum differs, and when a file of Google Drive or Yandex Disk was not saved; its
  page says why. What was skipped on an FTP server, in a bucket or in Nextcloud is in **Details**.
- A document of Google Drive that was saved in several formats is one file, with
  **Other formats** under it.
- A capture of [only what changed](files-and-storage.md#only-what-changed) (since 0.5) shows all files. Those
  that did not change open from the earlier capture that has them, and their page names it. When that
  capture is not in the library, the file has a mark and cannot be opened.

Saved files are never opened by themselves. A page or a program is only downloaded, and a file that
can run on your computer carries a warning. A PDF is shown by the viewer of your browser: it
loads nothing from the network, but a link in it that you click opens in place of the interface; the
**Back** button returns.

## Read a blog

New in 0.4.

A capture made with [`cms.wordpress.api`](websites.md#a-wordpress-site-as-data-cmswordpressapi)
opens as the site itself: **Posts**, **Pages** and **Media**. A site of 50,000 posts opens in a few
seconds. Since 0.7 a [feed or a podcast](feeds.md) opens the same way, and an episode plays under its text.

- **Posts** have filters by category, tag, author and date. A category has the posts of the
  categories inside it too. When there are more than 200 tags, type the first letters of one. The
  names in the list are links to the same filters.
- **Search in the posts** takes the same queries as
  [`maruvan search`](../reference/cli.md#maruvan-search) and marks the words that it found. The first
  search after a new capture takes longer.
- **Pages** stand in the order of the site, each under the page that it belongs to.
- A post has its pictures, video, audio, tables and comments. A link to another post, page or file
  of the site opens it inside the capture; the **Back** button of the browser returns. A
  picture or a video that is not in the capture, and everything from other sites, is a link.
- **Previous** and **Next** go through the posts that the filter left.
- **Media** has all files of the site, the newest first, with a filter by type and a search by
  name. It works as [the file manager](#look-through-files), and says which post a file belongs to.

This is the text of the site and not its look. To keep the look too, save the site with
[`cms.wordpress.hybrid`](websites.md#data-and-a-web-copy-cmswordpresshybrid) (since 0.7): its captures open here
the same way, and **Open the web version** in a post shows its page as it looked. The **Back** button of the
browser returns to the post. A post behind a password is in the list, but the site does not give its text.

## Watch videos

New in 0.7.

A capture made with [`video.ytdlp`](video.md) opens as the channel or the playlist itself: what it says about
itself, how many subscribers it had, and a grid of its videos. A capture of one video opens the video at once.

- **List** shows the videos of one playlist, in its own order. Everything else has the newest first; **Order** also
  has the oldest and the most viewed first.
- **Search in the videos** looks in titles and descriptions, with the same queries as
  [`maruvan search`](../reference/cli.md#maruvan-search).
- A video has its player, description, tags, files and comments. The pinned comment is the first. A link to another
  video that the capture has opens it inside the capture.
- Under **Subtitles** choose a language: the words appear over the picture, and all of them below it. Click a line,
  or a chapter, to go there. **Automatic** subtitles were made by a program of the site.
- **Previous** and **Next** go through the videos that the filter left.

A video whose file is not in the capture stays in the grid with a mark. Your browser plays the file as it is, so it may
not know the format, such as `.mkv`: then there is a link to download it. In a capture of
[only what changed](video.md#save-the-channel-again) the order of a playlist is not known, so it is not offered.

## See what is on the disk

New in 0.4.

The tab **Capture files** of a project shows the [package](../concepts/capture-package.md) of a
capture: every file in it, whatever kind of capture it is. It works as
[the file manager](#look-through-files), and says what each file is for.

- **Begin with** has links to `maruvan.json`, which describes the capture, to `project.yaml` and to
  the job log.
- A file up to 100 MB is compared with its checksum when you open it. A mark says when a file was
  changed, is not on the disk, or came after the capture was saved. To check a whole
  capture, run [`maruvan verify`](../reference/cli.md#maruvan-verify).
- **The job log** lists what happened during the capture. **Show** leaves only warnings and errors, or
  adds the progress.
- **A WARC file** opens as its records: requests, responses and others, with a search by address and
  a filter by type. A record has its HTTP and WARC headers, the beginning of its content, and links to
  the records that belong to it, such as the request of a response. A saved page is shown as its
  source: to see it as a page, use **View**.
- **File in the package**, under a file in **View**, leads here. A file that is only in a WARC
  file, such as a document of a website, leads to its record.

A WARC file of 200 MB opens in about two seconds. The search goes through one file at a time.

## See what takes the space

New in 0.7.

**Disk space** in the library, below the collections, shows how much the storage takes and how much is free on its disk.
The same page opens from the message that the disk is nearly full.

- **What takes the space**: captures, the trash, the search index with the history of changes, and the catalog.
- **Kinds of data in the captures**: web pages, video, audio, pictures, documents, archives and others. A picture that is
  only in a WARC file counts as a web page.
- **Collections** and **Projects**, the largest first. A collection opens the list of its projects, and a project
  opens its page. What belongs to interrupted captures is named, because they stay until they go on or you delete them.

These numbers are the space on the disk, and the library shows the sizes of captures. A file that did not change
[is on the disk once](../reference/storage-and-environment.md#files-that-captures-share) for all captures of the
project, so a project can take much less than its captures together. The number of the trash is what emptying it gives back.

The page counts again when you open it and something has changed. **Count again** does it at any time. It deletes nothing:
use [`maruvan trash empty`](../reference/cli.md#maruvan-trash-empty) and the
[rules of a project](#keep-only-some-captures). In a terminal, [`maruvan storage usage`](../reference/cli.md#maruvan-storage-usage)
shows the same numbers.

## Search in everything

New in 0.4.

**Search** looks in posts, messages, pages, comments and files of all captures: the names of all files,
and the text of PDF, DOCX, ODT, TXT and Markdown. Type the words and press Enter.

- All the words must be there, in any of their forms: `lighthouses` finds `lighthouse`.
  `"A phrase"` finds the words as they are written, `-word` leaves out, `one OR another` finds
  either, `begin*` finds by the beginning.
- `author:Smith`, `site:example.org` and `type:pdf` look at the author, the site and the kind of
  thing. [All the fields](../reference/cli.md#fields-of-a-query).
- **Narrow the search** shows how many results there are of each kind, type of file, collection,
  project, platform, author and year. A click keeps only them, a second click takes the filter
  out. **Period** takes any two days.
- A result opens where it belongs: a message in the feed, a post in the blog, a file in its folder, a
  page in the copy of the site. A PDF opens at the page that was found. **Back** returns to the
  results.
- The address of the page has the words and the filters, so a search can be bookmarked while
  `maruvan serve` runs.

A new capture gets into the search by itself, a large one a little later. Until then the page
says how many captures are missing. Documents take longer, about a second for 90 pages: a file is found
by its name at once and by its text when Maruvan has read it. The page says how many are left.
Scans have no text and stay found by name; [what else is not read](../reference/cli.md#text-of-documents).
The documents of a website are found too. For a website that an earlier version saved, run
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) once.

**Ctrl+K** (**⌘K** on a Mac) on any screen opens **Add or find**: paste a link to save it, type words to
find them, or begin the title of a project to open it.

## Language, theme and keyboard

Choose the language and a light or a dark theme at the top of the page. The choice is kept in the
[settings file](../reference/storage-and-environment.md#the-settings-file). Dates are shown in the
time zone of your computer.

The languages are English, Russian and, since 0.4, Armenian, French and German. The names and
descriptions of all settings of a strategy are in English in every language. A date field has the
format of your browser.

Everything works from the keyboard, and the pages are checked against WCAG 2.1 AA.

## When something goes wrong

A message says what happened and what to do. For an error that Maruvan did not expect, the
details are in the [log file](../reference/storage-and-environment.md#log-folder), and the
message names its path. Add the last lines when you report the problem: they have no
passwords or tokens, but they name your projects.

## What still needs the terminal

Imports of mail and Google Takeout, logins, exports, deletion, and moving
the storage: see the [CLI reference](../reference/cli.md).
