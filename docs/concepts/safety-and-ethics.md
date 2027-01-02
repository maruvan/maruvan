# Safety and ethics

[Русская версия](../ru/concepts/safety-and-ethics.md)

Maruvan saves other people's resources. It should do that politely, without leaking the
user's secrets and without breaking the protections of a source. These rules are enforced
in the code, not left to the user or to an AI agent that drives the tool (requirement
FR-AGT-07): an agent cannot talk Maruvan out of them.

## Politeness to sources

Maruvan behaves like a careful visitor by default.

- **Rate limits per host.** The defaults are 2 requests per second and 2 connections per
  host (`network.per_host_rps`, `network.per_host_connections`). `maruvan describe --json`
  shows them under `defaults`. The rate holds for all of Maruvan on the computer: captures
  that run at the same time, in workers of the queue, an MCP server or several terminals,
  take turns for a host instead of adding up their rates. External tools such as `wparc`
  keep their own rate.
- **Jitter.** `network.jitter` (0 to 1) adds a random share to the interval between
  requests, so they do not come with clockwork regularity.
- **Retry-After.** Responses 429, 500, 502, 503 and 504 are retried with a growing delay.
  A `Retry-After` header sets the delay; Maruvan waits at most 10 minutes. Each wait is
  reported as a `wait` event.
- **Blocking.** When a source keeps answering 429, refuses with 403 or 451, or a browser
  page shows only a bot check (`cf-mitigated: challenge`), the run stops with exit code 7
  (`blocked`) instead of pushing harder. `web.site.http` is the exception for single URLs: it
  retries a 429 later, records the final answer and goes on with the crawl. When a site
  refuses everything, the pages that opened before too, the crawl stops as well (since 0.2).
- **Limits.** Crawling strategies stop at limits of pages, bytes, files and time
  (`max_pages`, `max_bytes`, `max_duration` and others), and `--dry-run` shows the plan and
  estimate before anything is downloaded.
- **Honest User-Agent.** Maruvan introduces itself as
  `Maruvan/<version> (+https://github.com/maruvan/maruvan)`, so a site owner can find out
  what the tool is. A project can override it with `network.user_agent`. Browser strategies use the User-Agent of the
  browser.

Network settings: [project file reference](../reference/project-file.md#network).

## robots.txt

The `network.robots_policy` field of a project decides how `robots.txt` is applied
([ADR-0006](../adr/0006-robots-policy.md), in Russian):

| Value | Behavior |
|---|---|
| `pages` (default) | Rules apply to HTML pages found by links and in sitemaps. Resources of allowed pages (CSS, scripts, images, fonts, media) are always fetched. `Crawl-delay` is respected |
| `all` | Rules apply to every request, page resources included. `Crawl-delay` is respected |
| `ignore` | `robots.txt` is not applied. The choice is recorded in `warcinfo` and `maruvan.json` |

The groups for the `Maruvan` user agent are used; without one, those for `*`. Wildcards (`*`,
`$`) work, and the longest rule that fits decides, as RFC 9309 says
([examples](../guides/websites.md#robotstxt-and-politeness)).

When `robots.txt` disallows the start URL, the run stops with exit code 2 and saves
nothing. The strategy option `save_disallowed_seeds: true` of `web.site.http`,
`web.site.browser` and `web.page.browser` saves it anyway; it is an explicit decision of the user.

The policy applies to the web strategies: `web.site.http`, `web.site.browser`, `web.site.browsertrix`, `web.page.browser` and
`telegram.channel.preview`. `web.site.browsertrix` follows the rules for pages, and refuses a project with `all`. API and protocol strategies (wikis, feeds, FTP, S3, Nextcloud) and
local imports do not use `robots.txt`; their manifest records `robots_policy: "n/a"`.

## Secrets

Secrets never go into project files, logs, WARC files, manifests, exports or test
fixtures (FR-AUTH-04).

- **No secrets in project files.** A URL with a password (`https://user:password@…`) in a
  project is refused. `network.headers` cannot set `Authorization`, `Cookie`,
  `Proxy-Authorization` or `X-Api-Key`. A secret value comes from the environment
  (`${VAR}`) or from a credential reference.
- **Credentials by reference.** A project lists references such as
  `browser_profile:work` or `client_cert:portal` in `credentials`. A strategy can use only
  the references its project lists. The credentials themselves stay on the computer in
  folders that only the OS user can open (mode 0700). See
  [logins and client certificates](../guides/logins-and-certificates.md).
- **A project does not choose where a secret goes.** A client certificate, an application
  password, an API key and the cookies of a login are sent only to the hosts you named with
  `maruvan auth add`, whatever the project file says
  ([ADR-0033](../adr/0033-credential-binding.md), in Russian).
- **A login of yours stays alive.** A crawl with the cookies of a login does not open links
  that log out ([ADR-0035](../adr/0035-cookies-import.md), in Russian).
- **You type passwords yourself.** `maruvan auth login browser` opens a visible browser;
  Maruvan never sees the password. The passphrase of an encrypted client key, a
  WordPress application password and an API key are typed at the prompt of
  `maruvan auth add` and kept in the keyring of the operating system
  ([ADR-0034](../adr/0034-os-keyring.md), in Russian), or come from `MARUVAN_CRED_<NAME>` at
  run time.
- **URL masking.** Secret query parameters (`access_token`, `key`, `token`, `api_key`,
  `apikey`), URL passwords and the hash of Telegram invite links (`t.me/+…`,
  `t.me/joinchat/…`) become `<masked>` in WARC target URIs, URL headers
  (`Referer`, `Location`, `Content-Location`), the manifest, the project copy, the README,
  events, log messages and the job log. `${VAR}` references stay as they are.
- **Header masking.** `Authorization`, `Proxy-Authorization` and `X-Api-Key` are always
  masked in WARC. A project masks more headers with `network.mask_headers`, for a token
  header of a site.
- **Cookie masking** ([ADR-0016](../adr/0016-cookie-masking.md), in Russian). In an
  anonymous capture, `Cookie` and `Set-Cookie` are the crawler's own session cookies and are
  recorded as they are. When the project lists credentials, sends a header of
  `network.mask_headers`, or a URL carries a secret parameter, cookies are masked too. `network.mask_cookies: always` masks them in every
  capture.
- **No host names.** WARC file names and `warcinfo` do not contain the name of the
  computer. The manifest records which client certificate or cookies went to which hosts, but
  never the certificate subject or a cookie.

The list of masked headers and parameters is written into each WARC `warcinfo` record and
into `maruvan.json`, so a reader of the archive knows what was hidden.

## No bypassing of protections

Maruvan does not bypass access control: no paywall circumvention, no CAPTCHA solving, no
evasion of bot checks. Logins are the user's own: made by the user in a browser, or an
application password the user created. If a source refuses access, the run stops with a
clear exit code: 4 (`needs_access`) for 401, a refused login or a right the source says is
missing, 7 (`blocked`) for 403 without a reason, 451, rate limits, used-up quotas and bot
checks, 8 (`unavailable`) for 404 and 410. `web.site.http` records such answers for single
pages of a crawl and goes on. A message about a block suggests a proxy: Maruvan uses only one
that you name, and never against a rate limit or a quota.

Extensions cannot widen this either. Crawl hooks of `web.site.http` can narrow a crawl and
suggest URLs, but suggested URLs still pass scope, `robots.txt`, ignore sets, trap guards
and limits, and a hook can only add to the politeness delay.

## What Maruvan does not do

From the [concept](../01-concept.md) (section 12, in Russian):

- It is not a cloud service. It runs on the user's computer or the user's own server.
- It does not replace institutional web archives at the scale of Heritrix, but can hand
  data over to them.
- It does not bypass protections, paywalls or CAPTCHA.
- It does not conduct covert monitoring of private persons.
- It does not edit saved content. Captures are immutable.

## Privacy of the user

- **Local-first.** Everything runs locally, without an account and without a cloud
  service.
- **No telemetry.** Maruvan sends nothing about its use anywhere.
- **Only the sources you ask for.** The network requests of a run go to the target and the
  resources it links to, within the scope of the strategy.
- **AI is optional.** Language model features are **Planned (0.9)**; when they come, they
  will be off by default and use the user's own key
  ([ADR-0012](../adr/0012-llm-byok.md), in Russian). See the [roadmap](../roadmap.md).

## Responsibility of the user

Maruvan gives polite defaults, but the user decides what to archive. Respect the terms of
the sources, copyright and the privacy of people in the saved materials. Use
`robots_policy: ignore` and `save_disallowed_seeds` only when you have a reason, such as
preserving your own site or a resource at risk of disappearing.
