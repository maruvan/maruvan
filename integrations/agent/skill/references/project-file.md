# Project file (`project.yaml`)

A project describes one resource and how to save it. It is a public contract with a JSON
Schema; `maruvan project validate` checks it against the schema and against the options of
its strategy. Keep one project per resource, in its own folder.

## Create

Prefer `maruvan project new` over writing YAML by hand for anything with a URL: it runs
detection, fills `target` from the chosen candidate and drafts a title and description.

```bash
maruvan project new URL --strategy ID --scope SCOPE --name NAME --title "Title" -o DIR/project.yaml --json
```

- `--strategy` and `--scope` pin the choice the user made. Without them and with several
  options, the command exits with code 2 and lists the options. `--scope page` saves only what
  is at the address, a home page too, never the site around it. `--scope section` saves that page
  of a website and the pages under it.
- `--set KEY=VALUE` sets a strategy option; repeat it for several. Keys and value types come
  from `options_schema` of the strategy in `maruvan describe --json`.
- `--collection NAME` groups projects (a campaign, a topic).
- `--template NAME` fills in the sections of a template, such as a schedule (`maruvan templates list --json`). Use one when
  the user names it or wants what it gives, and say what it fills in. For several projects of one kind,
  `maruvan templates save NAME --from PROJECT --json` makes a template, after a yes.
- The JSON result has `path`, `text` (the YAML), `strategy`, `candidate` and `problems`.
- `--force` overwrites an existing file: ask the user before replacing their file.

Local imports have no URL and are written by hand: see
[local-imports.md](local-imports.md).

## Fields

| Field | Notes |
|---|---|
| `maruvan` | Format version, `"1.0"`; `"1.1"` when `target.path` is used, `"1.3"` for `notify` and `keep`. `maruvan project upgrade FILE` writes the newest one and keeps a copy of the file |
| `kind` | Always `project` |
| `name` | Machine name: lowercase Latin letters, digits, hyphens; unique in the collection |
| `title`, `description` | For people. Replace the drafted description with a real one when the user gives details |
| `collection`, `tags`, `language`, `operator`, `rights`, `notes` | Optional metadata |
| `target` | `url` (http, https, ftp) or `path` (local), plus `type` and `scope` from detection |
| `strategy` | `id`, optional `version` range, `options` (validated against `options_schema`) |
| `network` | Politeness and connection settings, see below |
| `credentials` | References `kind:name`, such as `browser_profile:main`. Never secret values |

Keys starting with `x-` are allowed for the user's own notes.

## Network

Leave `network` out unless the user needs something specific; defaults are in `defaults` of
`describe`.

- `robots_policy`: `pages` (default), `all` or `ignore`. Use `ignore` only on an explicit
  request (see the rules in `SKILL.md`).
- `per_host_rps`, `per_host_connections`, `jitter`: politeness. The rate is shared by all
  captures of the computer, so parallel runs of one site do not speed it up. Lower them for
  a fragile server. Raise them only when the user explicitly asks for a faster crawl of a
  site they run, never to get past rate limits or a block.
- The internet connection of the user is no setting of a project. When captures take too much of it, the
  user puts `bandwidth: 2MB` (a second, for all captures together) into the settings file
  `~/.config/maruvan/config.yaml`; `MARUVAN_BANDWIDTH=2MB` before a command is for one run.
- `limits` (`max_items`, `max_bytes`, `max_duration`): size limits for any strategy; they
  become its own options, and an explicit stricter option in `strategy.options` wins. A run
  stopped by one exits with code 3, and its JSON result names the limit: tell the user which
  limit and ask before raising it.
- `proxy`, `user_agent`, `headers`, `timeouts`, `tls_verify`, `ca_bundle`, `host_overrides`,
  `bind_address`, `ip_family`: only when the user asks or a problem calls for it. Headers
  must not carry secrets.
- `mask_cookies`: `auto` (default) or `always`.
- `mask_headers`: headers to mask in WARC (format `1.2`), for a token header a site
  wants. Its value in `headers` is a `${VAR}` the user sets; never write the token itself.

A value may refer to the environment as `${VAR}` or `${VAR:-default}`. This is how a proxy
address can stay out of the file. Never put a secret value in the file itself.

## Limits

Caps that a strategy enforces are its own options, named `max_*` in `options_schema` (pages,
bytes, files, messages, duration). Set them through `--set` or under `strategy.options`.
Read their descriptions and defaults in `describe` instead of guessing.

## Validate

```bash
maruvan project validate DIR/project.yaml --json
```

The result has `valid` and, per file, `problems` with a location and a message. Exit code 5
means at least one error. Fix the file and validate again until it is valid. A directory
argument validates every project file inside it.

## Edit after a run

Edit the copy you wrote, validate, dry-run. If the stored copy in the storage differs from
the file, `maruvan run` exits with code 6. Ask the user before passing `--force`, which
replaces the stored copy.
