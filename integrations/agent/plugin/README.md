# Maruvan plugin for Claude Code

[Maruvan](https://github.com/maruvan/maruvan) saves websites, Telegram channels, wikis,
cloud folders, exports and mailboxes into open archive formats: WARC/WACZ for web traffic,
files in their structure, entities as JSON, all inside a BagIt package with a provenance
manifest. This plugin brings it into Claude Code:

- the `maruvan` agent skill, which drives the `maruvan` command line when you ask in plain
  words ("save this channel");
- the `maruvan` MCP server (`maruvan mcp`), which Claude Code starts with the plugin;
- `/maruvan:archive URL`: detect the resource, create a project, make a dry run, start the
  capture after your yes, verify it and report the package with its paths;
- `/maruvan:archive-status [project]`: running and finished captures, projects and their
  latest captures. It only reads.
- `/maruvan:archive-search QUERY`: find posts, messages, pages, files and letters in your
  captures, and read the whole text of a result. It only reads.

## Requirements

Maruvan 0.2 or newer with the `mcp` extra on `PATH`: Claude Code starts the plugin's
server as `maruvan mcp --require-elicitation`. The plugin does not install Maruvan.

Maruvan 0.2 is not on PyPI yet, and `uv tool install "maruvan[mcp]"` today installs 0.1,
which has no MCP server. Until the release, use Maruvan from a checkout, as below. From 0.2
on (**Planned (0.2)**):

```bash
uv tool install "maruvan[mcp]>=0.2"
```

Browser recording, Telegram accounts and some other strategies need more extras or tools;
`maruvan describe --json` and `maruvan tools status` tell what is installed. Captures go
to the storage chosen with `maruvan storage use`, or to `MARUVAN_STORAGE` when it is set in
the environment Claude Code starts from; `maruvan storage show` tells which folder that is.

## Try it from a checkout

In the root of a checkout of the repository, `uv sync` installs Maruvan with the `mcp`
extra into `.venv/`:

```bash
uv sync
```

Activate that environment, so that its `maruvan` comes first on `PATH`; the plugin's
server is looked up there:

```bash
. .venv/bin/activate
```

Start Claude Code from the same shell with the plugin of the checkout:

```bash
claude --plugin-dir integrations/agent/plugin
```

`maruvan version` in that shell shows which Maruvan the server runs.

## Install from the marketplace

**Planned (0.2)**: this needs Maruvan 0.2 from PyPI.

```text
/plugin marketplace add maruvan/maruvan
/plugin install maruvan@maruvan
```

The marketplace takes the plugin from the `main` branch. Claude Code updates an installed
plugin when its `version` changes, and that version is the version of Maruvan: it changes
with a release, not with every change on `main`. Between releases, try newer changes from
a checkout with `--plugin-dir`.

## Who says yes

Nothing is downloaded before a dry run of the same, unchanged project and your own answer
to the question the MCP server asks: the source, the estimate, the size limits, and whether
to start. The answer goes from you to the server, past the model. The plugin starts the
server with `--require-elicitation`, so approving a tool call never counts as that answer:
a session that cannot show the question, such as a headless `claude -p`, starts nothing.
Run such captures with `maruvan run` in a terminal. Rate limits, `robots.txt` and secret
masking are enforced by Maruvan itself. Logins are yours to make, in a terminal, with
`maruvan auth login`.

`/maruvan:archive` may call the tools that read, detect, create projects and run them
without asking for each call; cancelling and exporting ask first. `/maruvan:archive-status`
and `/maruvan:archive-search` may call only tools that read. The first search after a
large capture takes longer: the server adds it to the search index in the `search/`
folder of the storage. The command asks you
before it replaces an existing project (`replace=true`). A replacement changes the project
file only: the captures stay, each with the project file it was made with, and a project
file edited by hand since Maruvan last wrote it is never replaced.

## More

- [MCP server](https://github.com/maruvan/maruvan/blob/main/docs/reference/mcp.md)
- [Automation and AI agents](https://github.com/maruvan/maruvan/blob/main/docs/guides/automation-and-agents.md)
- [ADR-0029: the plugin](https://github.com/maruvan/maruvan/blob/main/docs/adr/0029-claude-code-plugin.md) (in Russian)

The skill under `skills/maruvan/` is a copy of `integrations/agent/skill/`, made by
`scripts/sync_plugin_skill.py`; edit the original. License: MIT OR Apache-2.0.
