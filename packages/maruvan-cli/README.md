# maruvan

Command line tool of Maruvan: save websites, WordPress sites, Telegram channels, wikis, FTP
servers, S3 buckets, Nextcloud shares, Yandex Disk and Google Drive folders, mail and Google
Takeout exports into open formats (WARC/WACZ, BagIt, JSON Lines), with 18 built-in strategies.
Work in a browser window with `maruvan serve`, or with the commands: `detect`, `project new`,
`run`, `view`, `search`, `verify`, `export` (WACZ, BagIt ZIP, JSON Lines, CSV and a static HTML
view), `cite` and [others](https://github.com/maruvan/maruvan/blob/main/docs/reference/cli.md).

```bash
uv tool install maruvan
```

Extras: `maruvan[view]` replays saved websites (ReplayWeb.page, under AGPL-3.0-or-later),
`maruvan[browser]` records pages in a browser (Playwright), `maruvan[telegram]` reads Telegram
with an account (Telethon), `maruvan[mcp]` is the MCP server for AI agents.

Documentation: [docs/README.md](https://github.com/maruvan/maruvan/blob/main/docs/README.md).

```bash
maruvan describe --json
maruvan detect https://example.org/report.pdf
maruvan project new https://example.org/report.pdf -o report.yaml
maruvan project validate project.yaml
maruvan run project.yaml --dry-run
maruvan run project.yaml
maruvan captures list report
maruvan export report --format wacz -o report.wacz
```

`maruvan run` prints its progress to stderr: the project folder in the storage, the capture
folder, the crawl limits, a progress line, warnings, and a summary at the end. The result
(`saved: PATH`, a plan, a `--json` document) goes to stdout.

| Flag | Output on stderr |
|---|---|
| (none) | milestones, progress line, warnings, errors, summary |
| `-v`, `--verbose` | also every saved URL with its status and size, and short pauses |
| `--debug` | also HTTP requests, Python logs and tracebacks of unexpected errors |
| `-q`, `--quiet` | only errors |
| `--progress json` | JSON Lines events (schema `event`) instead of text |

The flags work after the command (`maruvan run project.yaml -v`) and, for every command,
before it (`maruvan --debug detect example.org`). With `--json` stderr stays empty unless
`-v`, `--debug` or `--progress` is given.

The storage is `~/Library/Application Support/maruvan/storage` on macOS,
`~/.local/share/maruvan/storage` on Linux and `%LOCALAPPDATA%\maruvan\storage` on Windows.
Choose another one with `maruvan storage use DIR`, `--storage DIR` or the `MARUVAN_STORAGE`
variable; `maruvan storage move DIR` moves it.
