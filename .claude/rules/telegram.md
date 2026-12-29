---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/telegram/*.py"
  - "tests/telegram_fake.py"
  - "tests/telegram_fixture.py"
  - "tests/chats_fixture.py"
  - "tests/test_telegram_*.py"
  - "tests/test_listed_telegram.py"
  - "docs/development/telegram-live-check.md"
---

# Telegram strategies

## The strategies

- `telegram.channel.preview` in `telegram/` (HTML of t.me/s/ through the small DOM of `htmltree.py`,
  no parser dependency; tests use the fake preview of `tests/telegram_fixture.py`).
- `telegram.channel.mtproto` in `telegram/` (user account, ADR-0003: the port `TelegramClientPort`
  in `client.py`, the only Telethon import in `telethon_client.py`, optional `telegram` extra; login
  `maruvan auth login telegram` with prompts in the user's terminal, sessions `telegram:NAME`; tests
  use the fake client of `tests/telegram_fake.py`, never Telegram).

## Sessions

Telegram sessions (`telegram:NAME`, ADR-0003) are 0700 folders with the client session and the
user's API keys, made by `maruvan auth login telegram` (phone, code and 2FA only at its prompts,
never arguments); a lock file lets one job use a session at a time.

## robots.txt of the preview

`robots.py` reads robots.txt (the rule `crawl.md`).

The preview asks for it in every run, and a feed that is closed in a resumed run ends the capture as
partial: with a `UsageError` there every later run would end the same way, and the capture would
never be finished.

## Messages that a capture does not have

`cms.wordpress.api` asks the site about every known record that a capture does not have, and each
answer is a line (`checked.py`, the rules `history.md` and `wordpress.md`).

`telegram.*` do the same with the numbers of messages (`telegram/absent.py`, `_absent` of both
strategies): a gap proves nothing, because the preview shows an album under one number. They ask
only within what the run read, not when the name was another chat before (`other_chat`,
`other_channel`), and give a `part` when not all have an answer; `media_line` names every file that
is not saved.

## Failures of the connection

A strategy with a protocol of its own makes `ConnectionLost` and `Unreachable` itself (the rule
`network.md`).

So does `telegram.channel.mtproto` (`connect_failure` of `telethon_client.py`): `_mapped` keeps what
Telegram answers (`TelegramError`, `MediaUnavailable`) apart from a connection that is gone, and a
5xx is a `ServerFailure`, which leaves out one file or thread (`_lose`, `put_back`). `_until_lost`
ends a request with its connection, because Telethon never answers one that comes while it connects
again.

A file reference that expired is a `StaleReference`, which stays inside `download_media`: it asks
for the message again as long as every new one gives a part.

`nothing_saved` of a `MaruvanError` is `True` unless a strategy says that the error came in the
middle: this one does for every error once it is `started`, so a chat that is gone (`ChatNotFound`)
does not delete what may be its only copy, and `_same_chat` refuses to go on with another one that
has its name. `_start` writes `cursor` last: a state without it is not started. Tests in
`tests/test_telegram_interrupted.py` break off a run at every request and after every write.
