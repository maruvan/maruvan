# Telegram

[Русская версия](../ru/guides/telegram.md)

Two strategies save Telegram:

- `telegram.channel.preview` saves a public channel **without a Telegram account**. It
  reads the web preview `https://t.me/s/<name>`: the feed of messages, their photos,
  videos, voice messages and stickers, and records every page in WARC, so the capture also
  opens as a web copy of the feed.
- `telegram.channel.mtproto` saves a channel, group or chat **through your own Telegram
  account** over the Telegram API: the full history, documents and media of any size,
  edits, reactions and, if you want, the comments under posts. See
  [With your account](#with-your-account-telegramchannelmtproto).

Both write messages of the same shape, so the [HTML view](export.md) and the
[interface](interface.md#read-a-channel) show them alike.

An export that Telegram Desktop made needs neither: see
[import of Telegram Desktop](local-imports.md#telegram-importtelegram_desktop) (new in 0.7).

## When to choose which

| | `telegram.channel.preview` | `telegram.channel.mtproto` |
|---|---|---|
| Account | not needed | your own, logged in once |
| What | public channels with a web preview | public and private channels, groups and chats you are a member of |
| Comments, documents, large files | no | yes |
| Web copy (WARC) | yes | no: the Telegram API is not HTTP |
| Risk | none for an account | Telegram can limit or ban accounts that read a lot |

For a public channel `maruvan detect` lists both and recommends the preview. Invite links
(`t.me/+…`, `t.me/joinchat/…`) and links such as `t.me/c/…` get only the account strategy.

## Without an account: `telegram.channel.preview`

### Quick example

```bash
maruvan detect @example_channel
```

```bash
maruvan project new https://t.me/example_channel -o project.yaml
```

```bash
maruvan run project.yaml
```

`maruvan detect` accepts a `@name`, `t.me/name`, `t.me/s/name` and links to posts. A link to
a post such as `https://t.me/example_channel/123` is detected as a post and as its channel.
Only the channel has a strategy, so `maruvan project new` drafts a project for the channel.

### A project file

```yaml
maruvan: "1.0"
kind: project
name: example-channel-2026
title: "Example channel: 2026"
description: Messages of the public channel @example_channel for 2026, with media.
language: en
target:
  url: https://t.me/example_channel
  type: telegram.channel
  scope: channel
strategy:
  id: telegram.channel.preview
  options:
    date_from: 2026-01-01
    date_to: 2026-12-31
    download_media: true
```

### Options that matter

- `date_from` and `date_to`: the oldest and the newest day to save, as `YYYY-MM-DD`. The
  feed is read from the newest message back; reading stops once a page goes past
  `date_from`.
- `max_messages`: stop after this many messages, newest first.
- `download_media` (on by default): save photos, videos, voice messages and stickers. Turn
  it off to save only the text and the web copy.
- `max_file_bytes` (default 500 MB): media files larger than this are cut.
- `page_delay` (default 1.5 s): the pause between pages of the feed.

All options: [strategy reference](../reference/strategies.md#telegramchannelpreview).

`robots.txt` of `t.me` is respected under the default `network.robots_policy: pages`. If it
disallows the feed, the run stops and says so; `robots_policy: ignore` saves it anyway
([ADR-0006](../adr/0006-robots-policy.md)). If it disallows only the page `t.me/<name>`, that
page is left out: the title and the description come from the feed, without the exact number of
subscribers.

The capture is resumable: an interrupted run continues from the page it stopped at. It reads
`robots.txt` again: if the feed is disallowed by then, the capture ends as partial with the
messages it has. See [interrupted and large captures](large-captures.md).

### What you get

```
data/
├── web/                                 WARC of the feed pages, styles, scripts, images
│   └── …                                and media, in the WACZ layout
├── raw/telegram_preview/channel.json    the channel: title, description, subscribers
├── raw/telegram_preview/messages.jsonl  one line per message
├── media/<message id>/                  media files of each message
└── normalized/entities.jsonl.gz         channel, message and media entities
```

Each message keeps its text and HTML, date, author and signature, views, edits, the
source of a forward, the message it replies to, link previews, polls and links to its
media; media the preview does not give is listed as unavailable.

The web part exports to WACZ and opens in a web archive player: see [export](export.md).

### Limits

- Only what the web preview shows: no comments, no detailed reactions.
- The preview does not give large files and documents, so they are not saved.
- Channels without a web preview, private channels and groups need the account strategy.

## With your account: `telegram.channel.mtproto`

It needs the Telegram library: `pip install "maruvan[telegram]"` (see
[installation](../getting-started/installation.md#optional-telegram-with-an-account)).

**Before you start.** The work goes through your account. Telegram can limit or ban
accounts that read a lot, so an account made for archiving is safer. Maruvan uses the
Telegram API; the [Telegram API terms](https://core.telegram.org/api/terms) apply, and so do
Telegram's terms on content licensing and AI scraping. Save only chats you may keep: a
capture holds what your account sees, including other people's messages.

### Log in once

```bash
maruvan auth login telegram --label main
```

Run it in your own terminal. It asks, at its own prompts:

1. `api_id` and `api_hash` of your Telegram application from
   [my.telegram.org](https://my.telegram.org) (or set `MARUVAN_TG_API_ID` and
   `MARUVAN_TG_API_HASH`);
2. your phone number;
3. the login code Telegram sends to your app;
4. your two-step verification password, if you have one.

The code and the password are typed without echo. Never send the code to anyone, an AI
assistant included: whoever has it has your account. The command refuses to run without a
terminal and never takes these values as arguments or from files.

The session stays on this computer in a folder only your OS user can open; the phone
number is not kept. Projects refer to it as `telegram:main`. `maruvan auth list` shows it;
`maruvan auth logout telegram:main` ends the session on Telegram and deletes it. See
[logins](logins-and-certificates.md#telegram-sessions).

### A project file

```yaml
maruvan: "1.0"
kind: project
name: example-channel-comments
title: "Example channel with comments: 2026"
description: Messages and comments of @example_channel for 2026.
target:
  url: https://t.me/example_channel
  type: telegram.channel
  scope: channel
credentials: [telegram:main]
strategy:
  id: telegram.channel.mtproto
  options:
    date_from: 2026-01-01
    comments: true
    max_media_bytes: 50MB
```

`maruvan project new … --strategy telegram.channel.mtproto` drafts it; add `credentials`
yourself.

### Options that matter

- `date_from`, `date_to`, `max_messages`: history is read from the newest message back.
- `comments`: also save the comments under channel posts (one request per post with
  comments, so slower).
- `media_types` (photo, video, document, audio, voice, round by default; an empty list
  saves text only) and `max_media_bytes` (default 100 MB).
- `join_invite`: for an invite link to a chat you are not in. The account joins the chat,
  and its members can see that. Without it, the run stops with exit code 4; the dry run
  shows the chat title without joining. The invite hash is the key to the chat: it stays
  in your project file and is masked everywhere else, in events and in the package.
- `incremental`: the next run saves only messages newer than the last capture.
- `batch_delay` (default 1 s) and `max_flood_wait` (default 3600 s), see below.

All options: [strategy reference](../reference/strategies.md#telegramchannelmtproto).

### Rate limits (FloodWait)

Telegram answers fast readers with "wait N seconds". Maruvan waits exactly that long and
shows it in the progress line, then goes on; requests for history never run in parallel.
A wait longer than `max_flood_wait` stops the run with exit code 7. The partial capture
is kept: run the same command after the given time and it continues.

### When the connection or the login ends

A run that loses its connection stops, and the partial capture is kept: run the same command again and it
continues, also in the middle of a file. The exit code is 8 when Telegram cannot be reached and 1 when the
connection breaks off or Telegram has an error of its own. The same happens when the session is ended in the
Telegram app or the account loses its access to the chat (exit code 4). Log in again with
`maruvan auth login telegram --label main` first; the label is the one in the project. With another label the
run stops, because another account may see something else.

The partial capture is also kept when Telegram refuses to give the history (exit code 1), and when the chat
is not found any more, because it was deleted or has another name (exit code 8). It may be the only copy, so no
later run deletes it. If the chat has another name, write the new address into the project file, and the same
capture continues. If the old name belongs to another chat by then, the run stops instead of mixing the two;
`--fresh` sets the old capture aside and saves the new chat.

A single file or comment thread that Telegram fails to give is left out instead, and the capture is partial
(exit code 3). After five in a row the run stops, and the next one asks for them again.

### What you get

```
data/
├── raw/telegram/channel.json      the chat: title, description, members, linked group
├── raw/telegram/messages.jsonl    one line per message, with the full API object
├── raw/telegram/comments.jsonl    comments, with the post they belong to
├── raw/telegram/accounts.jsonl    authors of group messages and comments
├── media/<message id>/            media of each message
├── media/comments/<comment id>/   media of comments
├── logs/skipped.tsv               media skipped by type or size, or not downloaded
└── normalized/entities.jsonl.gz   channel, message, comment, media and account entities
```

The manifest names the client, its version, the API layer and the account as
`telegram:main`, never the phone number.

### Limits

- Checked so far against a simulated Telegram only. The check on a real test account is
  deferred until my.telegram.org issues API keys again
  ([ADR-0025](../adr/0025-telegram-live-check-after-0-1-0.md), in Russian); its steps are in
  [Telegram check on a real account](../development/telegram-live-check.md).
- An `incremental` run does not look at older messages, so it finds no edits and no deletions among
  them. A run without it does: see [below](#save-the-channel-again).
- Channels that forbid saving content may refuse to give media.

## Save the channel again

Run the same project again and Maruvan makes a new capture, compares it with the earlier ones and
says what changed (since 0.5):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

[`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff) lists them, and with `--text`
shows the words that changed. [`maruvan captures history NAME URL`](../reference/cli.md#maruvan-captures-history)
shows all versions of one message.

That a number is missing does not mean that the message was deleted: the web preview, for example, shows
an album under one number. So Maruvan asks Telegram about every message that an earlier capture had and
this one does not have. A message is *gone* when Telegram says that there is none with this number. These
do not count as deleted:

- messages that this capture did not look at: older than `max_messages`, `date_from` or the start of an
  `incremental` run. The next full capture asks about them;
- messages for which Telegram gave no clear answer. The capture warns, and the next one asks again;
- all of them, when the name of the channel belonged to another channel in an earlier capture.

A file that was not downloaded this time does not make another version of its message.

- **Without an account** each question is a page of its own, with the pause `page_delay`, so one capture asks
  about at most 200 messages and the next one goes on. The pages are in the WARC files.
- **With your account** up to 99 messages fit into one request. With `comments: true` Maruvan asks about the
  comments too. It does not ask in small groups and in dialogs, where every account has its own numbers,
  and not about the history that a group hides from members who joined later. If Telegram shows a message
  that its history left out, the capture lacks it and is partial (exit code 3).

See the [history of a project](../reference/storage-and-environment.md#history-of-a-project) for
the rules.

## Related

- [Automation and AI agents](automation-and-agents.md): saving a channel
  [on a schedule](automation-and-agents.md#run-on-a-schedule) (since 0.5)
- [Strategy catalog, sections 1.5 and 1.6](../03-strategies.md) (in Russian)
- [ADR-0003: Telegram client](../adr/0003-telegram-client.md) (in Russian)
