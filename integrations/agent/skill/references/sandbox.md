# Hosted sandboxes: Claude.ai and Managed Agents

Read this when you run in a hosted sandbox rather than on the user's own computer: the code
execution environment of a chat on Claude.ai, a session of Claude Managed Agents, or
another container that the user does not see. The user cannot run commands there, and
everything in it disappears when the sandbox ends. When you cannot tell where you run, ask
the user.

The workflow, the rules and the yes before a download stay exactly as in SKILL.md. What
changes is how Maruvan gets there, what it can reach, and how the result gets to the user.

## Install Maruvan in the sandbox

On the user's computer you never install anything. In a hosted sandbox you may, because
it is yours and temporary. Install the CLI into its own environment:

```bash
python3 -m venv /tmp/maruvan-env && /tmp/maruvan-env/bin/pip install maruvan
```

Activate it in every command, since the shell may not keep it between calls:
`. /tmp/maruvan-env/bin/activate && maruvan describe --json`. If the sandbox has no `venv`
module, install into its own Python with pip instead. Then follow step 1 of SKILL.md:
compare the version and read the strategies.

If pip cannot reach PyPI, the sandbox has no network access; on the Claude API (the
Messages API with code execution) it never has. Tell the user: on Claude.ai, network
access for code execution is a setting (Settings, Capabilities; on Team and Enterprise
plans the owner of the organization sets it); otherwise Maruvan runs on their computer
(`uv tool install maruvan`). You can still draft the project file for them, as
[project-file.md](project-file.md) shows, and give it with the commands to validate it,
try it with `--dry-run` and run it there.

## What the sandbox can reach

A sandbox often reaches only some domains: package registries, or a list the user or their
organization allowed. `maruvan detect URL --json` then fails with exit code 8 and a
connection, DNS or proxy error, although the site works in the user's browser. Say that the
sandbox cannot reach that site, and offer two ways: allow the domain (or all domains) for
code execution, or run Maruvan on their computer. Never route around it with a proxy or
another service.

## Keep it small

The result is a file the user downloads from the chat, and the sandbox has time limits.
Claude.ai lets the user download files up to 30 MB.

- Write a size cap into every project before the dry run, from the strategy's
  `options_schema`: `max_bytes` or `max_total_bytes`, and `max_pages`, `max_files` or
  `max_messages` where the strategy has them. Name the caps in the plan.
- When the user wants more than fits, say so before the dry run: a large capture belongs
  on their computer.

## What does not work in a sandbox

- **Logins.** The sandbox holds none of the user's credentials, and `maruvan auth login`
  needs their own terminal and browser. A project that lists `credentials` cannot run
  here. Never ask the user to paste a password, a code, a token, a key or cookies into the
  chat.
- **A browser** (`web.page.browser`, `web.site.browser`) needs Chrome or Edge, which a sandbox does not
  have. `web.site.browsertrix` needs Docker or Podman, which is not there either. Offer an HTTP strategy, or Maruvan on the
  user's computer for that page or site.
- **External tools.** `maruvan tools status --json` lists them with an install hint. In a
  sandbox you may install one that the hint installs from PyPI (`wparc`, `ydiskarc`) into
  the same environment, with the version of the hint:
  `/tmp/maruvan-env/bin/pip install TOOL==VERSION`. Others (`readpst`) need the user's
  computer, and so do videos (`yt-dlp`): video sites often refuse the addresses of data centers.
- **Telegram through an account** (`telegram.channel.mtproto`) needs the user's login. The
  public web preview (`telegram.channel.preview`) works when the sandbox reaches t.me.
- **Continuing later.** An interrupted capture cannot be continued in another
  conversation: the sandbox and its storage are gone.

Files the user uploaded to the chat can be imported: a mailbox or a Google Takeout export
goes into `target.path` as in [local-imports.md](local-imports.md).

## Give the result to the user

After `maruvan verify` (step 7 of the workflow), export the capture into the folder that
your environment names for files to hand to the user, and attach the file:

```bash
maruvan export NAME --format wacz -o OUTPUT_DIR/NAME.wacz --json
```

Use `wacz` for web captures, `bagit` for the whole package of other captures, and `html`
with an `-o` that ends in `.zip` for a view that opens in a browser. If the file is larger
than the user can download, say so and offer a smaller capture instead of splitting it.
Pass the personal data `warnings` of the export to the user. Tell them that the copy in
the sandbox disappears: the downloaded file is their archive.
