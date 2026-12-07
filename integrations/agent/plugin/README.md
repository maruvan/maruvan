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

## Requirements

Maruvan 0.2 or newer with the `mcp` extra on `PATH`. The plugin does not install it:

```bash
uv tool install "maruvan[mcp]"
```

Browser recording, Telegram accounts and some other strategies need more extras or tools;
`maruvan describe --json` and `maruvan tools status` tell what is installed. Captures go
to the default storage, or to `MARUVAN_STORAGE` when it is set in the environment Claude
Code starts from.

## Install

```text
/plugin marketplace add maruvan/maruvan
/plugin install maruvan@maruvan
```

To try it from a checkout of the repository, with Maruvan from the same checkout:

```bash
claude --plugin-dir integrations/agent/plugin
```

## Who says yes

Nothing is downloaded before a dry run of the same, unchanged project and your own answer
to the question the MCP server asks: the source, the estimate, the size limits, and whether
to start. The answer goes from you to the server, past the model. A headless session
(`claude -p`) cannot show the question and starts nothing; run such captures with
`maruvan run` in a terminal. Rate limits, `robots.txt` and secret masking are enforced by
Maruvan itself. Logins are yours to make, in a terminal, with `maruvan auth login`.

`/maruvan:archive` may call the tools that read, detect, create projects and run them
without asking for each call; cancelling and exporting ask first.

## More

- [MCP server](https://github.com/maruvan/maruvan/blob/main/docs/reference/mcp.md)
- [Automation and AI agents](https://github.com/maruvan/maruvan/blob/main/docs/guides/automation-and-agents.md)
- [ADR-0029: the plugin](https://github.com/maruvan/maruvan/blob/main/docs/adr/0029-claude-code-plugin.md) (in Russian)

The skill under `skills/maruvan/` is a copy of `integrations/agent/skill/`, made by
`scripts/sync_plugin_skill.py`; edit the original. License: MIT OR Apache-2.0.
