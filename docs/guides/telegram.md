# Telegram channels

`telegram.channel.preview` saves a public Telegram channel without a Telegram account. It
reads the web preview `https://t.me/s/<name>`: the feed of messages, their photos, videos,
voice messages and stickers, and records every page in WARC, so the capture also opens as a
web copy of the feed.

## When to choose it

- The channel is public: it has a `@name` and its feed opens at `t.me/s/<name>` in a
  browser.
- You do not want to use a Telegram account for archiving.

Private channels, invite links (`t.me/+…`, `t.me/joinchat/…`) and links such as
`t.me/c/…` are recognized, but they need an account. Archiving with an account through
the Telegram API (`telegram.channel.mtproto`) is **Planned (0.1)**, see the
[roadmap](../roadmap.md).

## Quick example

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

## A project file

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

## Options that matter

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
([ADR-0006](../adr/0006-robots-policy.md)).

The capture is resumable: an interrupted run continues from the page it stopped at. See
[interrupted and large captures](large-captures.md).

## What you get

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

## Limits

- Only what the web preview shows: no comments, no detailed reactions.
- The preview does not give large files and documents, so they are not saved.
- Channels without a web preview, private channels and groups need the account-based
  strategy, which is **Planned (0.1)**.

## Related

- [Automation and AI agents](automation-and-agents.md): saving a channel on a schedule with
  cron today; built-in schedules are **Planned (0.2)**
- [Strategy catalog, section 1.5](../03-strategies.md) (in Russian)
- [ADR-0003: Telegram client](../adr/0003-telegram-client.md) (in Russian)
