# Project file

[Русская версия](../ru/reference/project-file.md)

A project file, usually named `project.yaml`, describes one export: what to save, with
which strategy and options, and how to reach the source. `maruvan run` takes it as input,
and every capture keeps a copy of it.

The format is defined by the JSON Schema `project`
(`schemas/src/maruvan_schemas/json/project-1.0.schema.json`, see
[Machine interface](machine-interface.md#json-schemas)). The design is recorded in
[ADR-0011](../adr/0011-project-format.md) and [ADR-0020](../adr/0020-local-import-target.md)
(in Russian).

## Example

```yaml
maruvan: "1.0"
kind: project
name: example-blog
title: "Example blog: full archive"
description: |
  Posts, pages and media of the example.org blog.
tags: [blogs]
language: en
collection: blogs
operator: "Example archiving team"
rights: "For research purposes"

target:
  url: https://example.org/
  type: website
  scope: site

strategy:
  id: web.site.http
  options:
    max_pages: 5000
    skip_types: [video]

network:
  robots_policy: pages
  per_host_rps: 1
  proxy: ${MARUVAN_PROXY:-}
  headers:
    Accept-Language: en

credentials: []

x-campaign: blogs-2026
```

## Syntax

- YAML 1.2, a safe subset: no anchors, aliases or custom tags, no duplicate keys. JSON is
  accepted too.
- Unknown fields are errors, except fields that start with `x-` (for your own notes and
  tools). `x-` fields are allowed at the top level and inside `target`.
- Errors and warnings name the line and the field:
  `maruvan project validate project.yaml`.
- **No secrets.** Fields named like `password`, `secret`, `token` or `client_secret` are
  rejected, and so is a URL with a password in it. Credentials are referenced by name in
  [`credentials`](#credentials); a strategy option may repeat a reference listed there, such as
  `api_key: api_key:drive`.

### Environment variables

String values may contain `${VAR}` or `${VAR:-default}`; Maruvan substitutes them from the
environment at run time. `$$` stands for a literal `$`. Substitution does not apply to
`kind`, `id` and `name`. A capture keeps the file as written, with the references, not the
values. Variables with the secrets of credentials (`MARUVAN_CRED_…`, `MARUVAN_TG_…`) are not
available to a project file: list the credential in [`credentials`](#credentials).

### Sizes and durations

Sizes are written as a number with a unit: `500MB`, `20GB` (`B`, `KB`, `MB`, `GB`, `TB`).
Durations are a number with a suffix: `30s`, `90m`, `12h`, `7d`, `2w`. Strategy options
also accept a plain number of bytes for sizes.

## Top-level fields

| Field | Required | Meaning |
|---|---|---|
| `maruvan` | yes | Format version: `"1.0"`; `"1.1"` when `target.path` is used, `"1.2"` when `network.mask_headers` is, `"1.3"` when `notify`, `keep`, `schedule.full_after` or a `schedule.every` in months is. A newer minor version than the installed Maruvan reads gives a warning. [`maruvan project upgrade`](cli.md#maruvan-project-upgrade) writes the newest one (since 0.5) |
| `kind` | yes | Always `project` |
| `id` | no | Permanent identifier `prj_…`, assigned on registration. Files kept outside the storage may omit it |
| `name` | yes | Machine name: lowercase Latin letters, digits and hyphens, up to 100 characters. Unique within the collection; it names the project folder in the storage. Change it with [`maruvan project rename`](cli.md#maruvan-project-rename): a name changed only in the file makes a new project |
| `title` | yes | Human title; goes into the package description |
| `description` | yes | What is saved and why |
| `tags` | no | List of strings |
| `language` | no | BCP 47 language tag of the resource, such as `en` or `ru` |
| `collection` | no | Collection name (same rules as `name`); `default` when absent |
| `operator` | no | Who maintains this export. Do not put personal contacts here unless intended |
| `rights` | no | Terms of use of the archived materials |
| `notes` | no | Free text |
| [`target`](#target) | yes | What to save |
| [`strategy`](#strategy) | no | How to save it; chosen by detection when absent |
| [`network`](#network) | no | Network settings |
| [`credentials`](#credentials) | no | References to credentials |
| [`limits`](#limits) | no | Size limits for every strategy |
| [`schedule`](#schedule) | no | When the project runs by itself (since 0.5) |
| [`notify`](#notify) | no | What the project tells you about (since 0.5) |
| [`keep`](#keep) | no | Which captures stay (since 0.5) |
| [`export`, `llm`](#export-llm) | no | Reserved for later releases |

## target

What to save: a link or, for import strategies, a local file or folder.

| Field | Meaning |
|---|---|
| `url` | Link to the resource: `http`, `https` or `ftp` |
| `path` | Local file or folder for import strategies (format `1.1`). A relative path is resolved against the folder of the project file, so the folder can move to another machine; `~` is the home folder |
| `type` | Resource type from detection, such as `website`, `website.mediawiki` or `telegram.channel`. When absent, detection runs at start |
| `scope` | `page`, `site`, `post`, `channel`, `account`, `folder`, `file`, `playlist`, `repository`, `collection` or `list` |

Either `url` or `path` is required. A project with `path` must name its strategy: local
files are not detected.

```yaml
maruvan: "1.1"
kind: project
name: mail-2020
title: Mail archive 2020
description: Exported mailbox.
target:
  path: ./export/mailbox.mbox
strategy:
  id: import.mail
```

## strategy

| Field | Meaning |
|---|---|
| `id` | Strategy id, such as `web.site.http`. `maruvan describe` lists the installed ones |
| `version` | Accepted strategy versions as a PEP 440 specifier, such as `>=0.1,<0.2`. Recorded; the current version does not check it yet |
| `options` | Strategy options, validated against the options schema of the strategy |

When `strategy` or `strategy.id` is missing, `maruvan run` detects the resource and chooses
a strategy; with several candidates it needs `--policy recommended`. The choice is written
into the stored copy of the project.

Options of every strategy: [Strategy reference](strategies.md).

## network

| Field | Default | Meaning |
|---|---|---|
| `robots_policy` | `pages` | `pages`: follow `robots.txt` for HTML pages, always load the resources of allowed pages; `all`: follow it for everything; `ignore`. `Crawl-delay` is honored with `pages` and `all` ([ADR-0006](../adr/0006-robots-policy.md)) |
| `per_host_rps` | `2` | Requests per second to one host, from all of Maruvan on this computer: captures that run at the same time share the turns of a host (FR-NET-15) |
| `per_host_connections` | `2` | Parallel connections to one host |
| `jitter` | `0` | Random share (0 to 1) of the interval between requests to a host |
| `proxy` | none | HTTP, HTTPS or SOCKS5 proxy URL, such as `http://proxy.example.org:3128` or `socks5://127.0.0.1:1080`. `project new --proxy` writes it, as `${MARUVAN_PROXY}` for a URL with a password ([CLI](cli.md#through-a-proxy)) |
| `user_agent` | `Maruvan/<version> (+https://github.com/maruvan/maruvan)` | `User-Agent` header. Browser strategies use the browser's own |
| `tls_verify` | `true` | `false` turns off certificate checks, for a site with an expired, self-signed or otherwise broken certificate: validation and every run warn, and the manifest records it. `project new --no-tls-verify` writes it for a site that fails the check ([CLI](cli.md#sites-with-a-broken-certificate)) |
| `ca_bundle` | none | Path to a CA bundle for corporate networks |
| `timeouts` | `connect: 10s`, `read: 30s`, `response: 30m` | `connect`; `read` is the longest pause between bytes; `response` limits one whole crawl response |
| `headers` | none | Extra request headers, such as `Accept-Language`. Headers with secrets (`Authorization`, `Cookie`, `Set-Cookie`, `Proxy-Authorization`, `X-Api-Key`) are not allowed. A header listed in `mask_headers` takes its value from the environment |
| `host_overrides` | none | Host name to IP address, for a site whose domain has lapsed while the server lives. Only the TCP address changes; URLs, `Host`, TLS name checks and cookies keep the host name. Not usable with `proxy` |
| `bind_address` | none | Local IP address to connect from |
| `ip_family` | `auto` | `auto`, `ipv4` or `ipv6`. With `auto`, a site that drops the TLS connection over IPv6 is asked again over IPv4 (since 0.7) |
| `mask_cookies` | `auto` | `auto`: mask `Cookie` and `Set-Cookie` in WARC only when the capture uses credentials or a URL with a secret; `always`: in every capture ([ADR-0016](../adr/0016-cookie-masking.md)) |
| `mask_headers` | none | More request and response headers to mask in WARC and the package, as `Authorization` is (format `1.2`). When `headers` sets one, its value must be a `${VAR}` without a default, and cookies are masked as with credentials. See [Secret headers](../guides/logins-and-certificates.md#secret-headers) |

Proxy, user agent, TLS settings, extra headers, host overrides and the rate limits are
recorded in the `warcinfo` record and in `maruvan.json`. Background:
[Safety and ethics](../concepts/safety-and-ethics.md).

## credentials

A list of references to credentials, by kind and name:

```yaml
credentials:
  - browser_profile:work
  - client_cert:portal
  - cookies:forum
  - app_password:blog
  - api_key:drive
```

| Kind | Created with | Used by |
|---|---|---|
| `browser_profile:NAME` | `maruvan auth login browser --label NAME` | `web.page.browser`, `web.site.browser` (option `profile`) |
| `client_cert:NAME` | `maruvan auth add client_cert --label NAME …` | HTTP(S) requests to the certificate's hosts; not used by browser strategies and `storage.ftp` |
| `cookies:NAME` | `maruvan auth add cookies --label NAME --file cookies.txt --host HOST` | `web.site.http`, `file.http` and the wiki strategies, for requests to the sites the cookies were added for (since 0.2) |
| `app_password:NAME` | `maruvan auth add app_password --label NAME --host HOST`; or `LOGIN:PASSWORD` in `MARUVAN_CRED_<NAME>` (or a file named by `MARUVAN_CRED_<NAME>_FILE`) at run time | `cms.wordpress.api` (option `app_password`), over HTTPS only |
| `api_key:NAME` | `maruvan auth add api_key --label NAME --host HOST`; or the key in `MARUVAN_CRED_<NAME>` (or a file named by `MARUVAN_CRED_<NAME>_FILE`) at run time | `cloud.gdrive.public` (mode `api_key`) |

A strategy can use only the credentials listed here. A capture that lists credentials masks
cookies in WARC. See [Logins and client certificates](../guides/logins-and-certificates.md)
and [ADR-0018](../adr/0018-browser-profiles.md), [ADR-0021](../adr/0021-client-certificates.md).

## limits

Size limits of the whole project, the same for every strategy (since 0.2,
FR-JOB-16):

```yaml
limits:
  max_items: 5000
  max_bytes: 20GB
  max_duration: 12h
```

| Field | Becomes the strategy option |
|---|---|
| `max_items` | `max_pages`, `max_files`, `max_messages` or `max_entries`, whichever the strategy has |
| `max_bytes` | `max_total_bytes` or `max_bytes` |
| `max_duration` | `max_duration`; weeks (`2w`) become days |

A limit replaces the default of the option. When `strategy.options` also sets the option, the
stricter of the two applies. A limit the strategy has no option for, such as any limit of
`import.mail`, is not applied: `project validate`, `run` and the dry run warn. The dry-run
plan lists the limits in force under `limits`.

A capture stopped by one of these limits ends as `partial` (exit code 3), and its job in the
catalog waits for you as `awaiting_input`, with the limit in its message. Raise the limit in
the project and run the same command again, or `maruvan jobs resume JOB_ID` for
`maruvan worker`: a strategy that can continue a crawl stopped by a limit (`web.site.http`)
continues it, others start a new capture.

## schedule

When the project runs by itself, since 0.5 (FR-SCH-01…03):

```yaml
schedule:
  every: 1d
  mode: incremental
  window:
    start: "22:00"
    end: "06:00"
```

| Field | Meaning |
|---|---|
| `every` | An interval: minutes, hours, days, weeks or months, such as `30m`, `6h`, `1d`, `2w`, `1mo`. The first run comes at once when the project has no capture, else that long after the last one. A daily run keeps its hour when the clocks change. Months need format `"1.3"` |
| `cron` | Instead of `every`: the five fields of crontab (minute, hour, day, month, day of the week), such as `"0 3 * * *"` for 03:00 |
| `mode` | `full`, or `incremental` to save [only what changed](cli.md#only-what-changed). Without it, as `maruvan run` |
| `full_after` | With `mode: incremental`: a full capture after this many incremental ones (default 30). Needs format `"1.3"` |
| `window` | A run may start only from `start` to `end`; it may end later. `22:00` to `06:00` goes over midnight |
| `catch_up` | Runs missed while the computer was off are made up for by one run (default `true`); `false` waits for the next |

All times are those of the computer that runs the project. Projects run by their schedule while
[`maruvan worker`](cli.md#maruvan-worker) or [`maruvan serve`](cli.md#maruvan-serve) is running, or when
cron calls [`maruvan schedule tick`](cli.md#maruvan-schedule-tick). The schedule in the storage counts:
register the file with `maruvan run` or `maruvan project import`, or write the section with
[`maruvan schedule set`](cli.md#maruvan-schedule-set). See
[Run on a schedule](../guides/automation-and-agents.md#run-on-a-schedule).

## notify

What a new capture of the project tells you about, since 0.5 (FR-SCH-04). Needs format `"1.3"`:

```yaml
notify:
  new: 1
  changed: 1
  gone: 5
  text: 20%
```

| Field | Meaning |
|---|---|
| `new` | From this many new objects on, those that came back included |
| `changed` | From this many changed objects on |
| `gone` | From this many objects on that are gone or missing |
| `text` | With `changed`: an object of which only the text changed counts from this share of its words on, in whole percent |
| `failed` | Tell when a run by the schedule fails or waits for you (default `true`) |

One condition that fits is enough, and what the section does not name is not told: `notify: {gone: 1}` is only
about what is gone. Without the section a project with a `schedule` tells of every change, and one without a
schedule of nothing. What *new*, *changed*, *gone* and *missing* mean says the
[history of a project](storage-and-environment.md#history-of-a-project). The first capture tells nothing.

The rules in the storage count: write them with
[`maruvan notifications rules`](cli.md#maruvan-notifications-rules) or in the interface. The notifications are in
[`maruvan notifications list`](cli.md#maruvan-notifications-list) and on the page **Monitoring**.

## keep

Which captures of the project stay, since 0.5 (FR-SCH-06). Needs format `"1.3"`:

```yaml
keep:
  last: 10
  daily: 30
  weekly: all
```

| Field | Meaning |
|---|---|
| `last` | The last captures, this many |
| `daily` | The last capture of a day, for this many of the last days that have one, or `all` |
| `weekly`, `monthly`, `yearly` | The same for weeks (from Monday), months and years |
| `only_copies` | A capture that has the last copy of something, such as a page that is gone, stays too (default `true`) |

A capture stays when one of the rules names it; the section needs at least one of the first five. After a new
capture the others go to the trash of the storage, where `maruvan trash restore` finds them. Only
[`maruvan trash empty`](cli.md#maruvan-trash-empty) deletes them for good. Without the section all captures stay.

Days are those of the clock of your computer, and only days with captures count: a project that rested for half
a year loses nothing by that. An annotated capture stays, and so does one that an incremental capture needs.
[`maruvan captures keep`](cli.md#maruvan-captures-keep) writes the section and says for each capture why it stays.

## export, llm

These sections are part of the format so that project files written today stay valid
later. The current version validates them but does not act on them; `project validate`,
`run` and the dry-run plan give a warning for each one that is set:

| Section | Purpose | Status |
|---|---|---|
| `export` | Exports after each run: `format` (`wacz`, `bagit`, `jsonl`, `csv`, `html`), `profile`, `to` | **Planned.** Use `maruvan export` today |
| `llm` | `policy` (`off`, `local_only`, `allowed`) and `tasks` | **Planned (0.9)**, see [ADR-0012](../adr/0012-llm-byok.md) |

## Templates

Since 0.5 a template has what new projects of one kind have in common (FR-PRJ-11). It is a project file with
`kind: template` and without what only one project has:

```yaml
maruvan: "1.0"
kind: template
title: News channels
description: Every six hours, not at night
for: [telegram.channel]

collection: news

# the newsroom looks at them in the morning
schedule:
  every: 6h
  window: {start: "06:00", end: "23:00"}
```

| Field | Required | Meaning |
|---|---|---|
| `maruvan`, `kind` | yes | The format version, as in a project, and `template` |
| `title` | yes | What the template is called: a text, or one for each language (`{en: …, ru: …}`) |
| `description` | no | What it is for, written the same way |
| `for` | no | The resource types it suits, such as `telegram.channel`; `website` means `website.wordpress` and the others too. Without it, all |
| `scope` | no | What to save of a link: `site`, `page`, `channel` and so on, as `--scope` |

`id`, `name` and `target` are errors here. Every other field is a section for the projects, with the same
rules as in a project file. `maruvan project new URL --template NAME` copies them into the new file as they are written, with
their comments; what you pass yourself (`--set`, `--collection`) wins. The new project does not know its template: a later
change of the template changes no project.

The name of a template is the name of its file, `news.yaml`, in the folder `templates` beside the
[settings file](storage-and-environment.md#the-settings-file). See
[`maruvan templates`](cli.md#maruvan-templates-list).

## Where project files live

A project file can live anywhere, for example in a git repository of an archiving
campaign. On the first `maruvan run` the project is registered in the storage: its copy goes
to `collections/<collection>/projects/<name>/project.yaml`. Later runs update the copy. If
the copy was changed by something else in between, such as
[in the interface](../guides/interface.md#change-the-settings-of-a-project), the run stops with exit code 6 until
you write the change into your file too or pass `--force`. See [Storage and environment](storage-and-environment.md).
