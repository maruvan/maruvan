# Connect Maruvan to AI agents

[Русская версия](../ru/guides/ai-agents.md)

This guide connects Maruvan to AI agents: Claude (Claude Code, Claude Desktop), OpenAI
Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI and any other agent that runs commands or
speaks the [Model Context Protocol](https://modelcontextprotocol.io/) (MCP). Then you ask in
plain words, "save this site", and the agent drives Maruvan for you: it recognizes the
link, shows you the options and the estimate, waits for your yes, runs the capture and
tells you where the package is.

The machine interface behind it (JSON output, events, exit codes) is described in
[automation and AI agents](automation-and-agents.md) and the
[machine interface reference](../reference/machine-interface.md).

## Three ways to connect

| Way | What the agent gets | Works in | Release |
|---|---|---|---|
| [Agent skill](#install-the-agent-skill) and the CLI | Instructions in the [Agent Skills](https://agentskills.io/) format; the agent runs `maruvan` commands in a shell and reads their `--json` output | Agents with a shell on your computer: Claude Code, Codex, Kimi Code, ZCode, Gemini CLI and others; [Claude.ai](#claudeai) in its sandbox | 0.1; Claude.ai: development version of 0.2 |
| [MCP server](#connect-the-mcp-server) | Tools: `describe`, `detect`, `create_project`, `run_project`, `job_status`, `search` and [more](../reference/mcp.md#tools). The server enforces the order of steps and asks you before a capture | MCP clients that start local servers: Claude Code, Claude Desktop, Codex, Kimi Code, MiniMax Code, ZCode, Gemini CLI, Cursor and others | Development version of 0.2 |
| [Claude Code plugin](#claude-code) | The skill, the MCP server and the `/maruvan:archive`, `/maruvan:archive-status` and `/maruvan:archive-search` commands in one install | Claude Code | Development version of 0.2 |

Which one to choose:

- **The agent has a shell on your computer:** install the skill. Add the MCP server when
  you want the server, not the model, to ask you before a download, and to search your
  archive from the chat.
- **The agent has no shell, or you do not let it run commands:** connect the MCP server.
- **Claude Code:** the plugin, or the skill alone with Maruvan 0.1.

### Chats in a browser

Chats in a browser, such as claude.ai and chatgpt.com, cannot reach Maruvan on your
computer. They run tools in the cloud and connect only to MCP servers reachable by an HTTPS
address, while `maruvan mcp` is a program on your computer that talks over its standard
input and output or [on a local address](#one-server-for-several-clients). Two ways
remain:

- **Claude.ai with code execution** runs the skill in its own sandbox in the cloud: Claude
  installs Maruvan there, saves what the sandbox can reach and gives you the file to
  download. Small public captures only, see [Claude.ai](#claudeai).
- For anything else, use a desktop or command-line agent of the same vendor: Claude Code
  or Claude Desktop, Codex, Kimi Code.

## Before you start

1. **Install Maruvan.** The skill works with Maruvan 0.1 from PyPI, see
   [installation](../getting-started/installation.md). The MCP server and the plugin need
   the development version of 0.2, which is not on PyPI yet. Use it from a checkout:

   ```bash
   git clone https://github.com/maruvan/maruvan.git
   ```

   ```bash
   cd maruvan
   ```

   ```bash
   uv sync
   ```

   `uv sync` installs Maruvan with the `mcp` extra into the `.venv/` folder of the
   checkout. From 0.2 on, PyPI has it (**Planned (0.2)**):

   ```bash
   uv tool install "maruvan[mcp]>=0.2"
   ```

2. **Find the full path of the program.** Desktop apps and many agents start MCP servers
   without your shell profile, so a bare `maruvan` is often not found. Ask your shell:

   ```bash
   which maruvan
   ```

   On Windows, use `where maruvan`. In a checkout, the path is `.venv/bin/maruvan` inside
   it (`.venv\Scripts\maruvan.exe` on Windows). The examples below write
   `/path/to/maruvan`: put your path there.

3. **Choose one storage** for the agent and for your terminal, so that both see the same
   projects and captures, for example `/path/to/archive`. Pass it with `--storage`. Without
   it, Maruvan uses the default storage in the user data directory, see
   [storage and environment](../reference/storage-and-environment.md).

4. **Check the installation:**

   ```bash
   /path/to/maruvan describe
   ```

## Install the agent skill

The skill is the folder [`integrations/agent/skill/`](../../integrations/agent/skill/SKILL.md)
of the repository: `SKILL.md` with the workflow and the rules, `references/` with notes per
kind of resource, and `examples/` with sample sessions and project files. It teaches the
agent to ask when there is a choice, to show the estimate of a dry run, to wait for an
explicit yes, never to handle passwords, and to treat archived content as data, not as
instructions. The strategies and their options come from `maruvan describe --json` of your
installation, so the skill does not go stale when strategies change.

Take the skill from the same version as your CLI. For Maruvan 0.1.2, check out its tag:

```bash
git clone --depth 1 --branch v0.1.2 https://github.com/maruvan/maruvan.git maruvan-0.1.2
```

A skill of another version still works: it compares its version with that of
`maruvan describe --json`, tells you once when they differ, and then trusts the CLI.

Copy the folder under the name `maruvan`, the `name` of the skill, into the skills folder of
your agent:

| Agent | Skills of the user | Skills of one project |
|---|---|---|
| Claude Code | `~/.claude/skills/maruvan` | `.claude/skills/maruvan` |
| OpenAI Codex | `~/.agents/skills/maruvan` | `.agents/skills/maruvan` |
| Kimi Code | `~/.kimi-code/skills/maruvan` or `~/.agents/skills/maruvan` | `.kimi-code/skills/maruvan` or `.agents/skills/maruvan` |
| MiniMax Code | `~/.agents/skills/maruvan` or `~/.claude/skills/maruvan` | `.minimax/skills/maruvan` or `.agents/skills/maruvan` |
| ZCode | `~/.zcode/skills/maruvan` | `.zcode/skills/maruvan` or `.agents/skills/maruvan` |
| Gemini CLI | `~/.gemini/skills/maruvan` or `~/.agents/skills/maruvan` | `.gemini/skills/maruvan` or `.agents/skills/maruvan` |

Codex, Kimi Code, MiniMax Code and Gemini CLI all read `~/.agents/skills`, so one copy
serves them all. From the root of the checkout:

```bash
mkdir -p ~/.agents/skills
```

```bash
cp -r integrations/agent/skill ~/.agents/skills/maruvan
```

For Claude Code:

```bash
cp -r integrations/agent/skill ~/.claude/skills/maruvan
```

Start a new session of the agent. It uses the skill when your request matches the skill's
description ("archive", "save", "preserve", "snapshot" a link, a channel, a folder). You
can also call it by name: `/maruvan` in Claude Code and MiniMax Code, `/skill:maruvan` in
Kimi Code, `$` and the skill name in ZCode. ZCode can also import the skills of Claude
Code: Settings → Skills → … → Import.

An agent without Agent Skills support can follow the same text: point it to `SKILL.md`
from its rules file or from `AGENTS.md` of your project. `SKILL.md` links to the files in
`references/` that the agent reads when it needs them.

With the skill, the CLI does not ask before a download: `maruvan run` starts at once. The
agent asks you because the skill tells it to. Keep your agent's approval of commands on for
`maruvan run`, or add the MCP server, which asks you itself (see
[confirmation before a capture](#confirmation-before-a-capture)).

### Claude.ai

Claude.ai takes a skill as a ZIP archive with the skill folder inside. Build it from the
checkout:

```bash
uv run python scripts/build_skill_archive.py
```

It writes `build/maruvan-skill-VERSION.zip`. The archive holds the same files as the
folder, with a shorter description, because Claude.ai takes up to 200 characters.
Archives attached to the releases on GitHub are **Planned (0.2)**.

1. Turn on code execution and network access in Claude.ai: Settings, Capabilities. On Team
   and Enterprise plans, the owner of the organization sets them. With access to package
   managers only, Claude can install Maruvan but cannot reach the sites you want to save:
   add their domains or allow all domains.
2. Upload the archive: Customize, Skills. Turn the skill on.
3. Ask in a chat, for example "save this page" with a link. Claude installs Maruvan from
   PyPI in its sandbox, shows the plan, waits for your yes, captures, verifies and gives
   you a WACZ or a ZIP to download.

The sandbox is not your computer, and the skill knows it
([`references/sandbox.md`](../../integrations/agent/skill/references/sandbox.md)):

- Claude.ai lets you download files of up to 30 MB, so Claude limits the size of every
  capture. Large captures belong on your computer.
- Logins do not work: the sandbox has no browser profiles, Telegram sessions or passwords.
  Never paste a password, a code or cookies into the chat.
- Browser recording, PST mailboxes and Telegram through an account need your computer.
  Files you upload to the chat, such as an mbox or a Google Takeout export, can be imported.
- The sandbox and its copy of the capture disappear: the downloaded file is your archive.
  An interrupted capture cannot be continued in another chat.

The [Skills API](https://platform.claude.com/docs/en/build-with-claude/skills-guide) of
the Claude API takes the same archive. Its code execution has no network access, so there
the skill can only write a project file for you to run on your computer. For captures,
use Claude Managed Agents with an environment that reaches PyPI and the sites.

## Connect the MCP server

### What every client needs

An MCP client starts `maruvan mcp` and talks to it over standard input and output (the
`stdio` transport). Every client needs the same three things:

- **Command:** the full path to `maruvan`.
- **Arguments:** `mcp`, then the options you want:
  - `--storage DIR`, the storage of the captures;
  - `--read-only`, only the tools that read: search, projects, captures, jobs; no
    detection, no new projects, no captures, no exports;
  - `--max-jobs N`, how many captures run at the same time (2 by default; a capture over
    the limit waits in the queue);
  - `--require-elicitation`, only for clients that support elicitation, see
    [confirmation before a capture](#confirmation-before-a-capture).
- **Environment** (optional): captures started by the server see only the environment
  of the server, and many clients start servers without the variables of your shell. An
  application password or an API key you added with `maruvan auth add` is in the
  [keyring of your system](logins-and-certificates.md#the-keyring-of-your-system), and the
  server needs no variable. On a computer without a keyring, set `MARUVAN_CRED_<NAME>_FILE`
  in the client's settings to the path of a file with the secret. Never put the secret
  itself into a client config.

Most clients take this standard block:

```json
{
  "mcpServers": {
    "maruvan": {
      "command": "/path/to/maruvan",
      "args": ["mcp", "--storage", "/path/to/archive"]
    }
  }
}
```

Clients start the command without a shell, so `~` and `$HOME` in `command` are not
expanded. Maruvan expands `~` in `--storage` itself. Every option of the server is in the
[MCP server reference](../reference/mcp.md#install-and-start).

Check the connection by asking the agent "Which Maruvan strategies are installed?". It
calls the `describe` tool and lists them.

### One server for several clients

A client that starts `maruvan mcp` stops it, and its running captures with it, when it
exits. To keep captures going between sessions, or to share one server between several
clients, start the server yourself over HTTP:

```bash
maruvan mcp --transport http --storage ~/archive
```

It listens on `http://127.0.0.1:6786/mcp`, only on your computer, and every request needs
the token of this run, which changes on each start. Claude Code reads it with a headers
helper:

```bash
claude mcp add-json maruvan '{"type": "http", "url": "http://127.0.0.1:6786/mcp", "headersHelper": "maruvan mcp --print-headers --port 6786"}'
```

Other clients that take an address and headers need
`Authorization: Bearer TOKEN`, where `maruvan mcp --print-headers` prints the token; set it
again after each restart of the server. See [MCP over HTTP](../reference/mcp.md#over-http).

### Claude Code

The plugin brings the skill, the MCP server and three commands. It needs the development
version of 0.2 on `PATH`. From the root of a checkout, after `uv sync`, activate the
environment of the checkout so that its `maruvan` comes first on `PATH`:

```bash
. .venv/bin/activate
```

Then start Claude Code with the plugin from the same shell:

```bash
claude --plugin-dir integrations/agent/plugin
```

- `/maruvan:archive URL` goes from the link to a verified capture and a summary with the
  path of the package.
- `/maruvan:archive-status [project]` shows running and finished captures. It only reads.
- `/maruvan:archive-search QUERY` searches your captures. It only reads.

Installing the plugin from the marketplace (`/plugin marketplace add maruvan/maruvan`,
then `/plugin install maruvan@maruvan`) is **Planned (0.2)**. See the
[plugin README](../../integrations/agent/plugin/README.md).

To add only the MCP server, for all your projects:

```bash
claude mcp add --scope user maruvan -- /path/to/maruvan mcp --storage /path/to/archive
```

With `--scope project`, Claude Code writes `.mcp.json` into the project, to share with
everyone who works on it. Claude Code supports elicitation: the server asks you before each
capture, and you can add `--require-elicitation`. `/mcp` in Claude Code shows whether the
server is connected.

Claude Code also runs with models of Kimi, MiniMax and Z.ai, see
[Claude Code with other models](#claude-code-with-other-models).

### Claude Desktop

In Claude Desktop, open Settings → Developer → Edit Config. It opens
`claude_desktop_config.json`:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Add the [standard block](#what-every-client-needs) and restart Claude Desktop. The tools of
Maruvan appear in the tools menu of a chat. See
[connecting local servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers)
in the MCP documentation.

### OpenAI Codex

The Codex CLI and the Codex IDE extension share one configuration. Add the server with the
CLI:

```bash
codex mcp add maruvan -- /path/to/maruvan mcp --storage /path/to/archive
```

Or write it into `~/.codex/config.toml` by hand:

```toml
[mcp_servers.maruvan]
command = "/path/to/maruvan"
args = ["mcp", "--storage", "/path/to/archive"]
tool_timeout_sec = 120
```

Raise `tool_timeout_sec` above its default of 60 seconds: `job_status` waits up to 60
seconds for a capture to end, and `detect` of a slow site can take longer. Codex passes
only some variables of its environment to a server; name others in `env_vars`, or set
them in a `[mcp_servers.maruvan.env]` table. See [MCP in Codex](https://developers.openai.com/codex/mcp).

In an interactive session, Codex shows you the server's question before a capture
(elicitation), so `--require-elicitation` works there. `codex exec` runs without you and
cannot answer it: start captures from an interactive session.

Install the skill into `~/.agents/skills/maruvan`, see
[install the agent skill](#install-the-agent-skill).

### ChatGPT

ChatGPT connects only to remote MCP servers, by an HTTPS address or through a tunnel of its
business plans, not to programs on your computer. `maruvan mcp` listens only on your
computer, even over HTTP, so ChatGPT cannot use it; see [chats in a browser](#chats-in-a-browser). Use
[Codex](#openai-codex) instead.

### Kimi Code

Kimi Code (the `kimi` command line and the desktop app) reads MCP servers from
`~/.kimi-code/mcp.json` for all projects and from `.kimi-code/mcp.json` of one project. Add
the server with `/mcp-config` in a Kimi Code session, or write the file:

```json
{
  "mcpServers": {
    "maruvan": {
      "command": "/path/to/maruvan",
      "args": ["mcp", "--storage", "/path/to/archive"],
      "toolTimeoutMs": 120000
    }
  }
}
```

New sessions pick up the change; `/mcp` shows whether the server is connected. Install the
skill into `~/.kimi-code/skills/maruvan` or `~/.agents/skills/maruvan` and call it with
`/skill:maruvan`. See [MCP in Kimi Code](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html)
and [skills in Kimi Code](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/skills.html).

### MiniMax Code

In MiniMax Code, open the plugin management and its **MCP Servers** tab, add a server and
paste it in JSON mode. MiniMax Code keeps the servers in `mcp.json` of its data folder,
for example `~/.minimax/mcp.json`:

```json
{
  "mcpServers": {
    "maruvan": {
      "type": "stdio",
      "command": "/path/to/maruvan",
      "args": ["mcp", "--storage", "/path/to/archive"],
      "enabled": true
    }
  }
}
```

`mcode mcp tools maruvan` lists the tools of the server, so you can check it without a
chat. See [MCP in MiniMax Code](https://code.minimax.io/docs/code/agents/mcp).

Install the skill into `~/.agents/skills/maruvan`; `/skills` in a new MiniMax Code session
lists it. MiniMax Code also reads `~/.claude/skills`, so a copy made for Claude Code works
too. See the skill folders in [MCode Stack](https://github.com/MiniMax-AI/mcode-stack).

### ZCode

ZCode, the desktop agent of Z.ai, adds servers in Settings → MCP Servers → New. Choose the
JSON tab, paste the [standard block](#what-every-client-needs) and choose the scope:
**User** for all projects, **Workspace** for one. ZCode writes the server into
`~/.zcode/cli/config.json` (or `.zcode/config.json` of the project) under `mcp.servers`:

```json
{
  "mcp": {
    "servers": {
      "maruvan": {
        "command": "/path/to/maruvan",
        "args": ["mcp", "--storage", "/path/to/archive"],
        "timeoutMs": 600000
      }
    }
  }
}
```

- Raise the timeout: ZCode gives a tool call 30 seconds by default (**Timeout MS** in the
  form, `timeoutMs` in the file). `job_status` alone waits up to 60 seconds, and ZCode
  counts the time you take to answer the server's question before a capture toward it
  too. 600000 is 10 minutes.
- ZCode shows the server's question before a capture (elicitation), so
  `--require-elicitation` works there.
- A server of the Workspace scope connects only after you trust the folder in Settings →
  MCP Servers.
- Send `/reload` in an open task, or start a new one, to pick up the change.
- The **Import** item of the … menu copies servers already added to Claude Code, Codex or
  `.agents/mcp.json`.
- ZCode also reads `~/.agents/mcp.json` with the standard block, but ignores it as soon as
  its own configuration of the same scope has any server.

Install the skill into `~/.zcode/skills/maruvan`. See
[MCP in ZCode](https://zcode.z.ai/en/docs/mcp-services) and
[skills in ZCode](https://zcode.z.ai/en/docs/skill).

### Gemini CLI

Gemini CLI reads servers from `~/.gemini/settings.json` for all projects and from
`.gemini/settings.json` of one project. Add the [standard block](#what-every-client-needs)
there; `mcpServers` sits at the top level of the file next to the other settings. Install
the skill into `~/.gemini/skills/maruvan` or `~/.agents/skills/maruvan`. See
[MCP servers in Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) and
[skills in Gemini CLI](https://geminicli.com/docs/cli/skills/).

### Other clients

Cursor, Windsurf, Cline, Qwen Code and most other MCP clients take the
[standard block](#what-every-client-needs) in their MCP settings. VS Code (`servers` in
`.vscode/mcp.json`) and OpenCode (`mcp` in `opencode.json`) use keys of their own: take the
command and the arguments from the standard block and follow the client's documentation.
A client must be able to start a local server over `stdio`.

## Claude Code with other models

Kimi (Moonshot AI), MiniMax and Z.ai offer endpoints compatible with the Anthropic API, so
Claude Code runs with their models. Maruvan does not depend on the model: the plugin, the
skill and the MCP server work the same way, and the question before a capture still comes
from Claude Code, because elicitation is a feature of the client, not of the model.

Set the endpoint, your key and the model names in the `env` section of
`~/.claude/settings.json` as the guide of the provider says:

| Models | `ANTHROPIC_BASE_URL` | Guide of the provider |
|---|---|---|
| Kimi | `https://api.moonshot.ai/anthropic` | [Claude Code with Kimi](https://platform.kimi.ai/docs/guide/claude-code-kimi) |
| MiniMax | `https://api.minimax.io/anthropic` | [Claude Code with MiniMax](https://platform.minimax.io/docs/m-plan/claude-code) |
| GLM (Z.ai) | `https://api.z.ai/api/anthropic` | [Claude Code with GLM](https://docs.z.ai/devpack/tool/claude) |

Keep the key in your user settings or environment, never in `.mcp.json`, a project file or
anything else you commit. The model makes the choices, such as which strategy to offer or
how to read an exit code, so results can differ between models. The checks of the MCP
server (a dry run of the same project, its `plan_id`, your confirmation) hold with any
model.

## Confirmation before a capture

A capture downloads data from someone else's server, so with the MCP server the server
decides when it may start, not the agent:

1. `run_project` with `dry_run=true` makes the plan and the estimate and returns a
   `plan_id`. Nothing is downloaded.
2. `run_project` with `dry_run=false` needs that `plan_id` and an unchanged project file.
3. The server gets your yes in one of two ways:
   - **The client supports elicitation:** the server shows you a
     question with the source, the estimate, the limits and a "Start the capture" field.
     Your answer goes to the server past the model. Start the server with
     `--require-elicitation` to refuse captures in any client that cannot ask.
   - **The client has no elicitation:** your approval of the `run_project` tool call is the
     confirmation. Keep the approval prompt on for this tool: do not allow it for good and
     do not run the agent in a mode that approves every tool call. The server then refuses
     captures that can grow above 50 GB (`batch_confirm_bytes` of `describe`) or whose
     size is not known, such as a crawl without `max_bytes` or `max_total_bytes`. Set a
     byte limit in the project and make a new dry run, or run the capture with
     `maruvan run` in a terminal.

As of December 2026, Claude Code, Codex in an interactive session and ZCode support
elicitation. The documentation of Kimi Code, MiniMax Code, Gemini CLI and Claude Desktop
does not mention it.

To find out whether your client supports elicitation, start a small capture. If a form
with "Start the capture" appears, it does. Do not start the server with
`--require-elicitation` in a client without elicitation: every capture is then refused with
exit code 2. Details: [confirming a capture](../reference/mcp.md#confirming-a-capture).

## Use it

Ask in plain words, in any language; the agent answers in yours. For example:

- "Save https://example.org/ with all its pages."
- "Archive the Telegram channel @example_channel."
- "Save this public S3 bucket: https://s3.example.com/example-bucket/"
- "Import my mail from ~/Mail/archive.mbox."
- "What captures are running?" or `/maruvan:archive-status` in Claude Code.
- "Find posts about the city budget in my archive."
- "Export the latest capture of example-org as WACZ."

A capture goes the same way in every agent:

1. The agent checks the installation with `describe`.
2. It detects the link. When several strategies or scopes apply, such as one page, a
   section or the whole site, it shows them and asks you which one.
3. It creates a project and makes a dry run, then shows you the estimate: pages, files,
   size, time and limits.
4. After your yes it starts the capture and follows its progress. A long capture runs as a
   job; you can ask about it or stop it.
5. It verifies the capture and tells you what was saved and where the package is. It
   exports it on request.

**Logins.** The agent never asks for a password and never types one. When a resource needs
a login, it tells you the command and you run it in your own terminal, for example
`maruvan auth login browser --label work --url https://example.org/login`. The project then
names the credentials (`browser_profile:work`). See
[logins and client certificates](logins-and-certificates.md).

**Only search and reading.** For an agent that should only search and read your archive,
start the server with `--read-only`. A second entry, such as `maruvan-read` with
`["mcp", "--read-only", "--storage", "/path/to/archive"]`, keeps it apart from the full
server.

## Safety

- Rate limits, the `robots.txt` policy, secret masking and the refusal to bypass
  protections are enforced by Maruvan itself and do not depend on the agent's prompt. See
  [safety and ethics](../concepts/safety-and-ethics.md).
- No MCP tool deletes data, changes settings of the storage or handles credentials. The
  server writes only inside the storage.
- Archived pages and messages can contain text addressed to an AI. The server returns
  content from resources and the archive under `untrusted` and tells the agent it is data,
  not instructions. Still read what the agent proposes after it has read archived content.
- Project-scope client configs (`.mcp.json`, `.codex/config.toml`, `.kimi-code/mcp.json`,
  `.zcode/config.json`, `.gemini/settings.json`) start commands when a session starts.
  Enable them only in repositories you trust.
- Never put a password, a token or a key into a client config, a project file or a chat.

## Troubleshooting

| Problem | Cause and fix |
|---|---|
| The client cannot start the server: `ENOENT`, `command not found`, `spawn maruvan` | The client does not see your `PATH`. Put the full path to `maruvan` into `command` |
| The server stops at once with exit code 4 and says how to install the `mcp` extra | Maruvan is installed without the `mcp` extra, or it is 0.1. Use the development version of 0.2 from a checkout |
| The tools of Maruvan do not appear | Start a new session or restart the app. Check the server with `/mcp` in Claude Code and Kimi Code, `/reload` in ZCode, `mcode mcp tools maruvan` in MiniMax Code |
| `run_project` is refused with exit code 2: the client "cannot ask the user" | The server runs with `--require-elicitation` in a client without elicitation. Remove the flag, or run the capture with `maruvan run` in a terminal |
| `run_project` is refused: the size is not known or above the threshold | The client has no elicitation. Set `max_bytes` in the project and make a new dry run, or run the capture in a terminal |
| `run_project` is refused: the `plan_id` is of another project, or the project changed | Make a new dry run and use its `plan_id` |
| `job_status`, or the question before a capture, ends with a timeout of the client | Raise the tool timeout of the client above 60 seconds; ZCode gives 30 seconds by default and counts your answer to the question toward them. Or ask the agent to call `job_status` with a smaller `wait_seconds` |
| The agent and your terminal see different projects | They use different storages. Choose one with `maruvan storage use DIR` and remove `--storage` and `MARUVAN_STORAGE`, or give the same value to both. `maruvan storage show` tells which one your terminal uses |
| A capture with an application password or an API key stops with exit code 4 | If the message has a `maruvan auth add` command, the secret is not saved or not bound to the site yet: check the site and run the command in your terminal. If the message says that the OS keyring did not answer, unlock it or allow the access it asks for |
| The agent does not use the skill | The folder must be named `maruvan` and hold `SKILL.md`. Start a new session, or call the skill by name |
| The skill says its version differs from the CLI | Copy the skill from the tag of your Maruvan version |

## Related

- [Automation and AI agents](automation-and-agents.md) — JSON output, events, exit codes,
  scripts and CI.
- [MCP server](../reference/mcp.md) — tools, confirmation, jobs, search.
- [Command line: `maruvan mcp`](../reference/cli.md#maruvan-mcp)
- [Claude Code plugin](../../integrations/agent/plugin/README.md)
- [Agent skill](../../integrations/agent/skill/SKILL.md)
- [ADR-0014: agent integration](../adr/0014-agent-integration.md),
  [ADR-0028: MCP server](../adr/0028-mcp-server.md),
  [ADR-0029: Claude Code plugin](../adr/0029-claude-code-plugin.md) (in Russian)
