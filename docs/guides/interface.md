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
   sides and what it will take. **Details** shows how the link was recognized.
3. Check the limits, the title and the description. **All settings of the strategy** has the
   rest; the names there are those of the
   [strategy reference](../reference/strategies.md).
4. Press **Save**. The page of the project shows the progress, and the capture opens there when it
   is ready.

A way that needs a login or a program that is not installed cannot be chosen and says why.
Set up a login in the terminal, then save this way with the commands: see
[logins](logins-and-certificates.md).

## Follow the jobs

**Jobs** lists what runs, what waits and what is finished, with the progress, the speed and the
journal of each job.

- **Pause** stops a capture and keeps what was saved. **Continue** goes on from there.
- **Cancel** asks what to do with the part that was saved: keep it for the next capture or move it
  to the trash. [`maruvan trash`](../reference/cli.md#maruvan-trash-restore) gives it back.
- **Needs your attention** has the jobs that wait for you. A capture that stopped at a limit can
  go on: enter a higher limit and press **Raise and continue**. The new limit is written into the
  project.

You can close the browser while something is being saved; the captures go on as long as the
command runs. After Ctrl+C the unfinished jobs wait in the queue for the next `maruvan serve`.

## Open what was saved

**Library** has all projects, by collection, with a search by title and address. A project has
three tabs:

- **View** opens a capture without a network: a website as a site, a channel as a
  [feed of messages](#read-a-channel), everything else as plain pages. Choose an older capture or
  another form above it.
- **Captures** lists all captures with their dates, contents, sizes and the last check.
- **Details** tells where a capture comes from, what was skipped, its checksum, a line for
  citation and the full manifest.

A capture made with a login and an import of a personal archive carry a warning: they may hold
personal data of other people.

## Read a channel

**Planned (0.4):** in the development version. In 0.3 a channel opens as plain pages.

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

## Language, theme and keyboard

Choose English or Russian and a light or a dark theme at the top of the page. The choice is kept
in the [settings file](../reference/storage-and-environment.md#the-settings-file). Dates are
shown in the time zone of your computer.

Everything works from the keyboard, and the pages are checked against WCAG 2.1 AA.

## When something goes wrong

A message says what happened and what to do. For an error that Maruvan did not expect, the
details are in the [log file](../reference/storage-and-environment.md#log-folder), and the
message names its path. Add the last lines when you report the problem: they have no
passwords or tokens, but they name your projects.

## What still needs the terminal

Several links at once, imports of mail and Google Takeout, logins, exports, deletion, and moving
the storage: see the [CLI reference](../reference/cli.md). Search in all
projects at once comes to the interface with 0.4 (**Planned**, see the [roadmap](../roadmap.md));
[`maruvan search`](../reference/cli.md#maruvan-search) has it now.
