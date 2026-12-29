---
paths:
  - "integrations/agent/**/*"
  - ".claude-plugin/marketplace.json"
  - "scripts/sync_plugin_skill.py"
  - "scripts/build_skill_archive.py"
  - "tests/test_agent_skill.py"
  - "tests/test_claude_plugin.py"
  - "tests/test_skill_archive.py"
---

# The agent skill and the Claude Code plugin

## The skill

`integrations/agent/` — `skill/` is the `maruvan` agent skill (Agent Skills format, English;
`SKILL.md`, `references/` per resource class, `examples/`), `evals/evals.yaml` the AC-18 test
requests (kept outside `skill/`). The skill reads strategies and options from `describe`, never
lists them. `tests/test_agent_skill.py` fails when a command, flag, option, strategy id or example
project in the skill drifts from the CLI, or when `metadata.version` differs from
`maruvan_core.__version__`: update the skill together with the CLI.

## The plugin

`plugin/` is the Claude Code plugin (ADR-0029): `.claude-plugin/plugin.json` (version = the shared
version), `.mcp.json` (`maruvan mcp --require-elicitation`), the commands `skills/archive/`,
`skills/archive-status/` and `skills/archive-search/` (MCP tools only,
`mcp__plugin_maruvan_maruvan__*`), and `skills/maruvan/`, a copy of `skill/` made by
`scripts/sync_plugin_skill.py` (edit the original, then run the script;
`tests/test_claude_plugin.py` checks the copy). The marketplace is `.claude-plugin/marketplace.json`
at the repository root.
