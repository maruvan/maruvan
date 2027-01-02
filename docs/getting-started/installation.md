# Installation

[Русская версия](../ru/getting-started/installation.md)

Maruvan is a Python program. It runs on macOS, Linux and Windows and needs
**Python 3.12 or newer**.

## Install from PyPI

Install the `maruvan` command with [uv](https://docs.astral.sh/uv/), which keeps it in its
own environment:

```bash
uv tool install maruvan
```

[pipx](https://pipx.pypa.io/) does the same:

```bash
pipx install maruvan
```

Or install it into a virtual environment of your own with pip:

```bash
pip install maruvan
```

Add the extras for browser recording and Telegram with an account when you need them:

```bash
uv tool install "maruvan[browser,telegram]"
```

The `mcp` extra adds the [MCP server](../reference/mcp.md) for AI agents (since 0.2), the
`view` extra [replays saved websites](#optional-replaying-saved-websites) (since 0.3).

Check that it works:

```bash
maruvan describe
```

## Install from a checkout

Get the source:

```bash
git clone https://github.com/maruvan/maruvan.git
```

```bash
cd maruvan
```

Install the `maruvan` command with all workspace packages into the current Python
environment. A virtual environment keeps it apart from the system Python:

```bash
python3 -m venv .venv && . .venv/bin/activate
```

```bash
pip install .
```

Check that it works:

```bash
maruvan version
```

```bash
maruvan describe
```

`maruvan describe` lists the installed strategies. All 19 built-in strategies are part of
the base install. `web.page.browser` and `web.site.browser` need the optional browser support below,
`telegram.channel.mtproto` the [Telegram library](#optional-telegram-with-an-account);
`import.mail` for PST files, `cms.wordpress.*` and `cloud.yandex_disk.public` need
[external tools](#external-tools).

## Use it from a development checkout

With [uv](https://docs.astral.sh/uv/) you do not need to install anything into your own
environment. `uv sync` creates `.venv/` with Maruvan, the development tools and Playwright:

```bash
uv sync
```

```bash
uv run maruvan --help
```

See [Development](../development/README.md) for the rest of the developer setup.

## Optional: browser recording

The strategies `web.page.browser` and `web.site.browser` and `maruvan auth login browser` drive a real browser
through [Playwright](https://playwright.dev/python/). Install it with the `browser` extra:

```bash
uv tool install "maruvan[browser]"
```

In a pip environment, use `pip install "maruvan[browser]"`.

Maruvan uses a browser that is already installed: Google Chrome first, then Microsoft Edge.
It never downloads a browser by itself. Without Chrome or Edge, download Chromium for
Playwright once:

```bash
python -m playwright install chromium
```

In a `uv sync` checkout Playwright is already installed as a development dependency.

## Optional: replaying saved websites

`maruvan view` shows a saved website as a site with
[ReplayWeb.page](https://replayweb.page) (since 0.3). Install it with the `view` extra:

```bash
uv tool install "maruvan[view]"
```

The extra adds the package `maruvan-replay`: ReplayWeb.page as its authors publish it, under
the AGPL-3.0-or-later. The other packages of Maruvan stay under MIT OR Apache-2.0. Other
captures open in `maruvan view` without the extra. In a `uv sync` checkout it is already
installed.

## Optional: Telegram with an account

`telegram.channel.mtproto` and `maruvan auth login telegram` talk to Telegram through
[Telethon](https://codeberg.org/Lonami/Telethon) (MIT). Install it with the `telegram`
extra:

```bash
uv tool install "maruvan[telegram]"
```

In a `uv sync` checkout Telethon is already installed as a development dependency. See
[Telegram](../guides/telegram.md#with-your-account-telegramchannelmtproto) for the login.

## Optional: PST mail files

`import.mail` reads mbox, EML, EMLX and Maildir on its own. Outlook PST and OST files go
through `readpst` from libpst (GPL-2.0, run as a separate program). Install it with your
package manager so that it is on `PATH`:

```bash
brew install libpst
```

```bash
sudo apt install pst-utils
```

```bash
sudo dnf install libpst
```

## External tools

Some strategies run other programs as separate processes:

| Tool | License | Used by | Install |
|---|---|---|---|
| `readpst` | GPL-2.0-or-later | `import.mail` for PST and OST files | see [above](#optional-pst-mail-files) |
| `wparc` | MIT | `cms.wordpress.api`, `cms.wordpress.hybrid` | `uv tool install wparc==1.0.10` or `pipx install wparc==1.0.10` |
| `ydiskarc` | MIT | `cloud.yandex_disk.public` | `uv tool install ydiskarc==1.1.0 --with tqdm`, or `pipx install ydiskarc==1.1.0` and `pipx inject ydiskarc tqdm` |
| `browsertrix-crawler` | AGPL-3.0-or-later | `web.site.browsertrix` | Docker or Podman, then `maruvan tools install browsertrix-crawler`, see [the guide](../guides/websites.md#crawl-a-large-site-with-browsertrix-crawler-websitebrowsertrix) |

Check which tools are installed, their versions and which strategies use them:

```bash
maruvan tools status
```

Maruvan never installs a tool by itself: the output says how to install a missing one, and
`maruvan tools install wparc` (or `ydiskarc`) installs a Python tool into the managed tools
folder when you ask, after a confirmation. It looks in that folder first, then on `PATH`; see
[Storage and environment](../reference/storage-and-environment.md#tools-folder).

## Optional: the agent skill

To let Claude Code archive on request in plain words, copy the agent skill from the
checkout into your skills folder:

```bash
cp -r integrations/agent/skill ~/.claude/skills/maruvan
```

See [Automation and AI agents](../guides/automation-and-agents.md#the-agent-skill). Skill
folders of other agents (Codex, Kimi Code, ZCode, Gemini CLI) and the MCP server are in
[connect Maruvan to AI agents](../guides/ai-agents.md).

## Where Maruvan keeps data

Captures go to the storage folder:

| OS | Default storage folder |
|---|---|
| macOS | `~/Library/Application Support/maruvan/storage` |
| Linux | `~/.local/share/maruvan/storage` |
| Windows | `%LOCALAPPDATA%\maruvan\storage` |

Pick another folder with `maruvan storage use DIR` (since 0.2), with
`--storage DIR` or with the `MARUVAN_STORAGE` environment variable. `maruvan storage move DIR`
moves the storage later, also to another disk.
Details: [Storage and environment](../reference/storage-and-environment.md).

## Next

Save your first resource: [Quickstart](quickstart.md).
