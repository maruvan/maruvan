# Telegram check on a real account

[Русская версия](../ru/development/telegram-live-check.md)

`telegram.channel.mtproto` is tested against a simulated Telegram (`tests/telegram_fake.py`).
This page is the manual check on the real Telegram servers that acceptance scenario AC-08
asks for. Release 0.1 ships without it, because my.telegram.org did not issue API keys
at the time ([ADR-0025](../adr/0025-telegram-live-check-after-0-1-0.md), in Russian).

The check covers four things:

- logging in from the terminal with a code and a 2FA password;
- saving a channel with its comments;
- handling FloodWait;
- logging out, which ends the session on Telegram's side.

A real FloodWait cannot be caused on purpose without risk to the account, so the automated
tests with the simulated client cover it (step 5).

## 0. Prepare

- **A test account.** Use an account with its own phone number, not a personal one.
  Telegram can limit or ban accounts that read a lot through the API.
- **API keys.** You need an `api_id` and an `api_hash` from my.telegram.org. For the
  official builds this is the application of the project, registered to a phone number the
  project controls ([ADR-0003](../adr/0003-telegram-client.md)). Never put the keys, the phone
  number or the codes into a chat, a project file or the arguments of a command.
- **A test channel.** Best is your own channel with a linked discussion group, 5–10 posts, a
  few comments and one document, so the check reads nobody else's data.
- **The CLI with Telethon.** From PyPI:

  ```bash
  uv tool install "maruvan[telegram]"
  ```

  Or from a checkout of `main`. The root project installs the four packages from their
  folders; Telethon is added by hand:

  ```bash
  pip install . "telethon>=1.40,<2"
  ```

  `maruvan version` must show the version under test.
- **A separate storage:**

  ```bash
  export MARUVAN_STORAGE=~/maruvan-ac08
  ```

## 1. Log in

```bash
maruvan auth login telegram --label test
```

The command asks for the `api_id` and the `api_hash` (the hash is not shown as you type),
then for the phone number, the code that Telegram sends and the 2FA password. Instead of
typing the keys, you can set `MARUVAN_TG_API_ID` and `MARUVAN_TG_API_HASH` in your shell.

Check:

```bash
maruvan auth list --json
```

- The list shows `telegram:test`.
- The folder in its `path` field is readable only by you: `ls -ld PATH` shows `drwx------`.

## 2. Write the project

```bash
maruvan detect https://t.me/CHANNEL --json
```

```bash
maruvan project new https://t.me/CHANNEL --strategy telegram.channel.mtproto --name ac08 -o ac08.yaml --set comments=true --set max_messages=300 --json
```

Add the login to the top level of `ac08.yaml`:

```yaml
credentials: [telegram:test]
```

```bash
maruvan project validate ac08.yaml --json
```

## 3. Dry run and capture

```bash
maruvan run ac08.yaml --dry-run
```

The plan shows the title of the channel, an estimate, and warnings about the account and
the Telegram API terms.

```bash
maruvan run ac08.yaml --progress json 2> ac08-events.jsonl
```

The exit code (`echo $?`) is 0, or 3 when large media files were skipped.

## 4. Check the capture

```bash
maruvan verify ac08 --json
```

`valid` is `true`.

```bash
maruvan captures show ac08 --json
```

`stats` count messages and comments above zero.

```bash
maruvan export ac08 --format html -o ac08-view
```

`ac08-view/index.html` shows the posts with their comments and the document.

```bash
find ~/maruvan-ac08 -name "*.session"
```

This finds nothing: the session never goes into a capture.

Optional: stop a run of a larger channel with Ctrl+C and run the same command again. It
continues where it stopped.

## 5. FloodWait

From a checkout of the repository:

```bash
uv run pytest tests/test_telegram_mtproto.py -k floodwait
```

If `ac08-events.jsonl` has a `wait` event (`grep '"wait"' ac08-events.jsonl`), write down
how many seconds it lasted and whether the job continued. Do not try to cause a FloodWait,
for example with `batch_delay: 0`.

## 6. Log out

```bash
maruvan auth logout telegram:test
```

Check:

- In the Telegram app, under Settings → Devices, the session of Maruvan is gone.
- `maruvan auth list --json` no longer shows `telegram:test`.
- The folder from step 1 is deleted.

## 7. Record the result

Write down:

- the date, `maruvan version` and the operating system;
- the exit code of each step;
- the counts of messages and comments;
- whether logging out worked.

Leave out the phone number, the keys, the codes and the content of the channel. The
result goes into [ADR-0025](../adr/0025-telegram-live-check-after-0-1-0.md) and the
[roadmap](../roadmap.md); errors found are fixed in a 0.1.x release.
