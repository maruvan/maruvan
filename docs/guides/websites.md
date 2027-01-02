# Websites and web pages

[Русская версия](../ru/guides/websites.md)

Four strategies save the web, and two more are for WordPress sites:

- `web.site.http` crawls a website over HTTP, without JavaScript. It follows links and
  saves pages with their styles, scripts, images and fonts. It is fast and polite and works
  for most sites.
- `web.site.browser` crawls a website in a real browser (an installed Chrome, Edge or
  Chromium; since 0.6). It opens every page, runs its scripts and scrolls it, so it saves sites
  that JavaScript builds. It is about ten times slower.
- `web.site.browsertrix` crawls a large or difficult website with Browsertrix Crawler, in a container of Docker or
  Podman (since 0.7).
- `web.page.browser` records single pages in the same browser. It takes a full-page
  screenshot too, and a PDF if you like. It saves only the pages you list and does not follow
  links.
- `cms.wordpress.api` saves posts, pages, comments and media of a WordPress site through
  its REST API, as data rather than as pages.
- `cms.wordpress.hybrid` saves the same data and a web copy of every post and page, in one
  capture (since 0.7).

All but `cms.wordpress.api` write WARC files in the WACZ layout, so a capture opens in any web archive player and
exports to WACZ without repacking.

## Which one to choose

| Situation | Strategy |
|---|---|
| A site, a section or a blog; pages are plain HTML | `web.site.http` |
| A big site: thousands of pages, resume after a stop | `web.site.http` |
| A site whose content appears only after scripts run, or on scroll | `web.site.browser` |
| The same, and the site has more than about 10,000 pages, or many videos | `web.site.browsertrix` (since 0.7) |
| One page or a few of such a site | `web.page.browser` |
| You need a screenshot or a PDF of the page | `web.page.browser` |
| The page needs your login | `web.page.browser` with a [browser profile](logins-and-certificates.md) |
| A site that JavaScript builds needs your login | `web.site.browser` with the same profile |
| A whole site needs your login, such as a forum | `web.site.http` with [the cookies of your login](logins-and-certificates.md#cookies-from-your-browser) (since 0.2) |
| The posts, pages and comments of a WordPress site as data | `cms.wordpress.api` |
| A WordPress site as data and as it looks | `cms.wordpress.hybrid` (since 0.7) |

For a link to a site, detection offers `web.site.http`, `web.site.browser` (since 0.6) and `web.site.browsertrix`
(since 0.7), so
`maruvan project new` asks which one to take: name it with `--strategy`, or pass
`--policy recommended`. Usually `web.site.http` is recommended. When the page has almost no text
and only a script can fill it, `web.site.browser` is, and the evidence of `maruvan detect --json`
says why ([how it is found](#is-it-a-javascript-site)). `web.site.browsertrix` is recommended only for such a site with more than
10,000 pages, and only when [it is ready](#setup) on your computer. For a link to a single page,
`web.page.browser` and `web.site.http` apply; the first is recommended when Playwright is
installed.

For a WordPress site, detection offers `cms.wordpress.api` and `cms.wordpress.hybrid` besides these;
see [a WordPress site as data](#a-wordpress-site-as-data-cmswordpressapi) and
[data and a web copy](#data-and-a-web-copy-cmswordpresshybrid). Wikis have their own
strategies: see [wikis](wikis.md).

## Crawl a website: `web.site.http`

### Quick example

```bash
maruvan detect https://example.org/
```

```bash
maruvan project new https://example.org/ --strategy web.site.http -o project.yaml
```

```bash
maruvan run project.yaml --dry-run
```

```bash
maruvan run project.yaml
```

`--dry-run` downloads no pages. It reads `robots.txt` and sitemaps and prints the plan as
JSON: the crawl rules after expansion (scope, hosts, ignore sets, limits) and warnings such
as a long `Crawl-delay`. It reads sitemaps for a minute at most, at the rate of the project, and
warns when that was not enough to count all pages (since 0.5). To know where the site is, it also asks
for the start URL and follows its redirects, but reads only the headers of the answers (since 0.6).
`estimate.pages` counts only the pages that `scope`, `include` and `exclude` keep, up to `max_pages`
(since 0.6).

### A project file

```yaml
maruvan: "1.0"
kind: project
name: example-news
title: Example News
description: The news section of example.org, with images.
target:
  url: https://example.org/news/
  type: website
  scope: site
strategy:
  id: web.site.http
  options:
    scope: prefix          # only URLs under https://example.org/news/
    max_pages: 5000
    max_bytes: 10GB
    exclude:
      - "\\?print=1$"
    skip_types: [video, disk_image]
network:
  robots_policy: pages
  per_host_rps: 1
```

All options with their defaults: [strategy reference](../reference/strategies.md#websitehttp).

### Scope

`scope` decides which URLs belong to the crawl. The start URL, extra `seeds` and the
targets of their redirects define it. When a start URL redirects to another host, the links that pages
had to that host before are followed too, after the other pages (since 0.6). This includes the pages that
only scripts name and the files that `external_requisites: false` left out until then.

| `scope` | What is crawled |
|---|---|
| `page` | Only the start URLs and their requisites |
| `prefix` | URLs on the same host whose path starts with the start folder |
| `host` | The whole host of the start URL |
| `domain` | The domain with all its subdomains (`www.` is dropped) |
| `auto` (default) | `page` when the target scope is `page`, otherwise `host` |

With `host` and `prefix`, `example.org` and `www.example.org` are one site (since 0.5): a link or
a sitemap that names the other one is followed at the host of your project, so a page is saved
once. If they are two different sites, exclude the other one: `exclude: ['//www\.example\.org/']`.
To save both hosts, each at its own address, add the second one to `seeds`.

#### One section of a site

Since 0.6, `--scope section` drafts such a project from the address of the section:

```bash
maruvan project new https://example.org/owner/project --scope section --policy recommended -o project.yaml
```

It saves the page at the address and the pages under it, with their images and styles, and nothing
beside them. The draft says how:

- For `https://example.org/news/`, and for a page in that folder such as `/news/index.html`, it is
  `scope: prefix`.
- An address without a slash at the end, such as `/owner/project`, needs more: its folder is all of
  `/owner/`. The draft adds an `include` with the address itself, so `/owner/project/issues` is saved and
  `/owner/project-two` is not.

Write the address as the site writes it in its links: a crawl takes `/Owner/Project` and
`/owner/project` for two addresses. A section that only the query names, such as
`viewforum.php?f=3`, is refused: write `include` for it yourself.

#### Rules of your own

Narrow the scope further with `include` and `exclude`: Python regular expressions searched
in the URL. `include` is asked about pages only, `exclude` about images, styles and other files of
a page too. `max_depth` limits the link depth from the start URLs (`0` means unlimited).

More start URLs:

- `seeds`: a list of extra start URLs.
- `seeds_file`: a file next to `project.yaml`, one URL per line, `#` starts a comment.
- Numeric ranges in start URLs: `https://example.org/page/{1..50}` expands to 50 URLs;
  `{001..100}` keeps the zeros. All start URLs together may not exceed `max_pages`.

`use_sitemaps` (on by default) adds the URLs of `sitemap.xml` and of the sitemaps listed in
`robots.txt`. A sitemap that redirects to another address is read there, a packed one
(`sitemap.xml.gz`) is unpacked, and mistakes in its XML do not matter (since 0.5). A sitemap index may
have many parts: a capture reads up to 1000 sitemaps (10 before 0.5). When a site names more, the log
warns with their number, and `logs/skipped.tsv` of the web copy lists them with the reason
`sitemap_limit`. To save the pages that only they name, put the addresses into `seeds_file`. Another
warning names the sitemaps that could not be read.

The crawl follows the redirects of the first start URL before it reads the sitemaps, because the targets
belong to the scope (since 0.6). When the site has moved to another host, the sitemaps of both addresses
are read: of the start URL and of the last address. Before 0.6 the pages that only the sitemaps of the
new host name were left out without a warning. The sitemaps of the other start URLs are not read, but
when one of them redirects to a new host, those of the first one are read again: they may name pages
there.

When a project keeps only a part of a site, only the pages that `scope`, `include` and `exclude` keep
count for `max_pages` (since 0.6). The crawl reads on until it has them all, so the first run may spend
some minutes on the sitemaps of a large site. Before 0.6 every address counted, and the pages of a
section that a later sitemap names were lost without a warning. An address that another rule leaves
out, such as `robots.txt` or `ignore_sets`, still counts. When `max_pages`, `max_bytes` or
`max_duration` ends the reading before the last sitemap, a warning names the limit and the number of
sitemaps left.

The sitemaps of a large site may name millions of pages outside the project. `logs/skipped.tsv` lists
the first 1000 of them, with the reason `out_of_scope` or `exclude`; the others are only counted, in
`coverage.skipped` of the manifest, each time a sitemap names them. As with links, an address that
`include` does not match is not listed; the log of the run has the number of all addresses left out.

`external_links: depth1` also saves the pages of other sites that the crawled pages link
to, one hop away. Requisites from other hosts (CDN images, fonts) are saved by default
(`external_requisites: true`); `requisites_depth` limits the hops from a page to its
requisites such as CSS imports and frames.

A public site cannot make Maruvan ask your computer or your local network: a link to
`http://localhost/` or `http://192.168.1.1/`, or to a name with such an address, is skipped with
the reason `internal_address`. This does not apply to an intranet site, whose own address is in
the local network, and to the hosts of your start URLs. Behind a proxy Maruvan does not know the
address of a name, so it checks only the addresses written in links.

### robots.txt and politeness

`network.robots_policy` applies to every web strategy ([ADR-0006](../adr/0006-robots-policy.md)):

| Value | Meaning |
|---|---|
| `pages` (default) | Pages follow `robots.txt`; requisites of allowed pages (images, CSS, scripts) are always fetched |
| `all` | Pages and requisites follow `robots.txt` |
| `ignore` | `robots.txt` is not applied |

With `pages` and `all`, `Crawl-delay` is honored, capped at 30 seconds. When `robots.txt`
disallows a start URL, the run stops with exit code 2 and saves nothing; set
`save_disallowed_seeds: true` (or `network.robots_policy: ignore`) to save it.

The rules are read as [RFC 9309](https://www.rfc-editor.org/rfc/rfc9309.html) says:

- `*` in a rule stands for any text, and `$` at its end for the end of the address:
  `Disallow: /*/tree/` closes `/owner/project/tree/main`, and `Disallow: /*.pdf$` closes
  `/files/report.pdf`, but not `/files/report.pdf?page=2`;
- the longest rule that fits decides, wherever it stands in the file. When an `Allow` and a
  `Disallow` are equally long, the page is allowed;
- the groups that name `Maruvan` count. Without one, those for `*` do.

What the rules leave out is in `logs/skipped.tsv` with the reason `robots.txt`. A capture that
is resumed or continued follows the `robots.txt` that the site has now: pages that wait in its
queue are checked again before they are asked for. It does not come back to a page that it
left out before.

Requests to one host are limited: by default 2 requests per second and 2 connections
(`network.per_host_rps`, `network.per_host_connections`). Responses with the statuses of
`retry_statuses` (default 429, 500, 502, 503, 504) are retried later in the crawl, after
`Retry-After` (up to 10 minutes) or a growing backoff. `network.jitter` adds a random share
to the interval between requests. More in [safety and ethics](../concepts/safety-and-ethics.md).

A host that answered before and then stops answering (timeouts, refused or dropped
connections on two different URLs in a row) is not given up at once: its URLs wait, with
pauses that grow from 30 seconds to 5 minutes, and do not lose their retries. The crawl goes
on when the host answers again. A host that stays silent for `max_host_outage` (default
`15m`) is given up. A host that never answered is given up after two failures.

A file whose answer breaks off in the middle is asked for again, up to `max_retries` times. If it never comes
whole, it is not saved: a warning and `logs/crawl.log.tsv` name it, and `stats.errors` counts it. The host is
there, so the crawl does not wait for it.

### Traps and noise

A crawl can fall into an endless calendar, a faceted search or a session id in every link.
Maruvan guards against that:

- URLs longer than 2048 characters, paths deeper than 20 segments and a segment repeated
  three times in a row are skipped as traps.
- `max_query_variants` (default 100) limits the URLs of one path that differ only in the
  query: the crawl takes that many, and the next ones are skipped with the reason
  `trap:query_variants`. A site that serves its pages from one script, such as
  `index.php?id=N`, needs a higher value; the log names the path when the guard starts to
  skip. You can raise the value for an interrupted crawl: stop it, change the option and
  run the same command. The resumed capture queues the URLs it had skipped, in the order
  they were found.
- `ignore_sets` are named lists of URL patterns that are never fetched. The default is
  `[global, nosortedindex]`. Built-in sets, taken from grab-site: `coppermine`, `facebook`,
  `forums`, `global`, `imdb`, `mediawiki`, `meetupeverywhere`, `nogravatar`, `noonion`,
  `nosortedindex`, `pinterest`, `reddit`, `singletumblr`, `twitter`, `youtube`. An entry
  ending in `.yaml` is your own set in a file next to `project.yaml`. `[]` turns them off.
- `strip_session_ids` removes ids such as `;jsessionid=`; `strip_params` removes query
  parameters by name pattern (default: `utm_*`, `fbclid`, `gclid`, `yclid`, `_openstat`).
- `dupe_detection` does not follow the links of a page whose content repeats an earlier
  page. Dates and counters in the text do not make a page different; the numbers in its links
  do, so every page of a photo gallery is followed. Directory listings are never treated as
  copies.

To see what a running or interrupted crawl is doing, look at its queue:

```bash
maruvan captures queue example-news --group-by prefix
```

See [interrupted and large captures](large-captures.md#look-inside-the-crawl-queue).

### Sites of a content management system

New in 0.7. Sites made with the same system have the same pages without content: logins, editing, search results,
printed versions, sorted lists. Maruvan recognizes the system from the first page of the site and does not
follow links to such pages. The profiles:

| Kind | Profiles |
|---|---|
| Sites and blogs | `bitrix` (1C-Bitrix), `dle` (DataLife Engine), `drupal`, `ghost`, `hostcms`, `instantcms`, `joomla`, `livejournal` (also Dreamwidth), `netcat` (also Gosweb), `squarespace`, `tilda`, `ucoz`, `wix`, `wordpress` |
| Forums | `discourse`, `invision`, `mybb`, `phpbb`, `smf` (Simple Machines Forum), `vbulletin`, `xenforo` |
| Wikis | `dokuwiki`, `mediawiki` |

`maruvan detect` gives the name as `cms` in `attributes`. `maruvan run --dry-run` names the profile and the signs
it was chosen by. So do the log and, in `maruvan.json`,
`coverage.crawl_profile`. Links that a profile left out are in `skipped.tsv` with the reason `profile:bitrix`.

A profile never leaves out:

- files of a page, such as its styles and pictures;
- pages that a sitemap of the site names;
- your start URLs, and the pages where they lead.

The option `crawl_profile` changes the choice:

| Value | What it does |
|---|---|
| `auto` (default) | The profile of the system that the first page shows |
| `none` | No profile: every link in the scope is followed |
| `bitrix`, `wordpress`, … | This profile, also when the site hides its system |
| `my-profile.yaml` | Your own profile, a file next to `project.yaml` |

```yaml
# my-profile.yaml
id: my-profile
ignore:                     # regular expressions for the path and the query; ^ is the start of the path
  - '^/calendar/'
  - '/print/?$'
ignore_params: [sort, 'filter*']  # links with these parameters are not followed
strip_params: [from]        # these are taken off the address
```

An interrupted capture goes on with the profile that it started with. The pages that earlier captures of a
project have, and its profile leaves out now, do not count as deleted from the site.

### Content options

- `remote_encoding`: the encoding of HTML pages. `auto` follows the HTML standard: byte
  order mark, the `Content-Type` header, `<meta>`, a guess. Set a label such as
  `windows-1251` for old sites that declare it wrong.
- `skip_types` and `accept_types`: categories (`video`, `audio`, `archive`, `disk_image`,
  `executable`, `document`, `image`, `stylesheet`, `font`, `script`), MIME types such as
  `image/*` or extensions such as `.iso`. With `accept_types`, only those types are saved
  besides HTML pages. The extension decides before the request; a URL without one is
  judged by the tag that links to it (`<img>` is an image, `<script src>` a script), then
  by `Content-Type`. A response sent as `application/octet-stream` is judged by its
  extension. `document` covers PDF, office and OpenDocument files, RTF, plain text, CSV,
  JSON, XML, EPUB, FB2 and DjVu.
- `max_file_bytes` (default 500 MB): a larger body is cut and marked truncated in WARC.
- `stream_limit` (default `60s`): endless audio and video streams are cut after this time.
- `js_link_extraction` (on by default) takes URL-like strings from JavaScript that fall
  inside the scope: absolute URLs and paths from the root in inline scripts and script
  files. In an event handler such as `onclick="showimg('../pictures/a.jpg')"` and in a
  `javascript:` link, a path relative to the page counts too, when it ends in a known
  file extension. A name that the code builds from parts is not found.
- `escaped_fragment`: for old AJAX sites, fetches `#!` URLs as `?_escaped_fragment_=`.
- `max_retries` (default 2) and `retry_statuses`: timeouts, network errors and the listed
  statuses are retried later in the crawl.
- `max_host_outage` (default `15m`): how long a host that answered before may stay silent
  before it is given up; its URLs wait meanwhile.
- `concurrency` (default 4): parallel workers; the per-host limits still apply.
- `hooks`: crawl hooks from plugins, by entry point name. A hook may only slow the crawl
  down, never speed it up.

Identical bodies inside one capture are stored once: later copies become WARC `revisit`
records.

### Content first: goal and priority

By default a crawl saves the requisites of a page (styles, scripts, images, fonts, frames)
before it goes on to the next pages, so every saved page replays as it looked. When the
text and the documents matter more than the look, and a limit or a site that goes away may
stop the crawl early, tell the crawler what the capture is for with `goal`:

| `goal` | Queue order | What is saved |
|---|---|---|
| `replay` (default) | `replay` | The whole site; each saved page replays |
| `content` | `content` | The whole site, but pages and documents first: a crawl stopped by a limit keeps more content |
| `text` | `content` | HTML pages, frames and documents (`accept_types: [document]`); no styles, scripts, images or media |
| `pages` | `content` | HTML pages and frames only (`accept_types: [text/html]`) |

```yaml
strategy:
  id: web.site.http
  options:
    goal: text
    max_pages: 20000
```

`priority` sets the queue order on its own and wins over the goal:

- `replay`: the requisites of a page before the next pages;
- `content`: `page`, `frame`, `document`, `archive`, `image`, `audio`, `video`,
  `stylesheet`, `font`, `script`, then everything else;
- a list of URL classes, such as `[document, page]`; unlisted classes go last.

The class of a URL is decided before the request: by its extension (`report.pdf` is a
`document`), else by the tag that links to it (`<img>` is `image`, `<iframe>` is `frame`,
`<link rel=stylesheet>` is `stylesheet`), else `page` for a link and `other` for a
requisite. A non-empty `accept_types` also wins over the goal.

Order matters only when the crawl stops early: a crawl that runs to its end saves the same
URLs in any order. The price of `content` is that a partial capture replays worse, since
the last pages have no styles yet. `maruvan run --dry-run` shows the expanded `goal`,
`priority` and `accept_types` in `rules`; the manifest records `goal` and `priority` in
`coverage` when they differ from `replay`. A resumed capture continues its queue in the
order of the current `priority`.

### What you get

```
data/
├── web/
│   ├── archive/maruvan-<time>-00000-<capture id>.warc.gz
│   ├── indexes/index.cdxj
│   ├── pages/pages.jsonl
│   ├── logs/crawl.log.tsv     fetched and failed URLs
│   ├── logs/skipped.tsv       URLs not saved and why
│   ├── datapackage.json
│   └── datapackage-digest.json
└── normalized/entities.jsonl.gz
```

The entities are the pages with their text and, since 0.4, the saved documents: PDF, office, book
and text files. [The search](../reference/cli.md#text-of-documents) finds them by name, and PDF, DOCX,
ODT, text and Markdown files by what is in them. Their content is only in the WARC files.

See [the capture package](../concepts/capture-package.md) and [export](export.md).

### Save the site again

Run the same project again and Maruvan makes a new capture, compares it with the earlier ones and
says what changed (since 0.5):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

[`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff) lists them, and with `--text`
shows the words that changed. [`maruvan captures history NAME URL`](../reference/cli.md#maruvan-captures-history)
shows all versions of one page.

That the crawl does not find a page does not mean that it was deleted: the site may only have dropped the
link to it. So after the last link Maruvan asks the site about every page and document that an earlier
capture had and that it did not come to. What opens is saved like any other page; `crawl.log.tsv` has
`earlier_capture` for it in place of the page with the link. A page is *gone* when the site answers 404 or
410, and the page that opened last still opens after that. These do not count as deleted:

- pages that answer 401, 403 or an error, or that lead to another address;
- pages that the project leaves out now (`scope`, `exclude`, `skip_types`, robots.txt), and all that a
  crawl stopped by a limit did not come to. The next capture that may ask about them does;
- all pages of a site that begins to answer 404 to everything. The capture warns;
- a page whose address has a secret, such as `token=`, because Maruvan does not keep secrets.

A page that says "not found" with the code 200 counts as changed, not as deleted. The questions are requests
like any other: they keep to the rate of the project and count for `max_pages`.

See the [history of a project](../reference/storage-and-environment.md#history-of-a-project) for
the rules.

### Only what changed

Since 0.5 a run can leave out what did not change:

```bash
maruvan run NAME --incremental
```

In the interface it is the button **Save only what changed**. The crawl asks for every page, document,
picture and style as always, because only the site knows whether one changed. But each request names the
version that an earlier capture has:

- a site that tells versions (`ETag` or `Last-Modified`) answers 304 without the content when it still has
  that one. This saves the traffic. Most sites do so for files, and many for pages;
- a site that sends the content again costs the traffic, but the same content is not saved twice;
- a page with a token or a counter in its HTML is another one in every answer, so it is saved again. Its
  text is still compared, and the capture does not count it as changed.

Maruvan reads the links of a page that did not change from the earlier capture, so the crawl finds the same
pages as a full one. It makes as many requests, at the same rate.

`maruvan view` and the interface show the whole site: they take what did not change from the capture that
has it. The date next to the address of such a page is that of the capture that saved it. A
[WACZ](export.md) has the whole site too.

- Maruvan trusts the site: a server that answers 304 for a page that did change is not noticed. A full
  capture finds it, so make one from time to time.
- `Last-Modified` counts only to the second, and only when the answer depends on nothing else (`Vary`).
- `continue_partial` does nothing in such a run: it goes on from the partial capture anyway, and
  downloads only what that one does not have.
- With another `remote_encoding` the pages are saved again, because their texts may differ.

An incremental capture needs the captures before it, back to the last full one. When one of them is not in
the storage, its pages are "not found" in the view, and `maruvan view` says so. See
[incremental captures](../concepts/capture-package.md#incremental-captures) and
[when a run makes a full capture](../reference/cli.md#only-what-changed).

### Limits

- No JavaScript: content that scripts build is not saved. Use
  [`web.site.browser`](#crawl-a-website-in-a-browser-websitebrowser) for such sites.
- It does not fill in login forms. With a login it works through
  [the cookies of your browser](logins-and-certificates.md#cookies-from-your-browser)
  (since 0.2) or a
  [client certificate](logins-and-certificates.md#client-certificates).
- Defaults stop a crawl at 10,000 pages, 5 GB or 12 hours (`max_pages`, `max_bytes`,
  `max_duration`). A crawl stopped by a limit is finished as `partial`, exit code 3. With
  a higher limit and `continue_partial: true` the next run goes on from it without
  downloading it again: see
  [Continue a crawl that a limit stopped](large-captures.md#continue-a-crawl-that-a-limit-stopped).
- A site that cannot be reached (refused connection, DNS failure, an untrusted
  certificate) ends the run with exit code 8 and nothing is saved. For a certificate of a
  private CA, set `network.ca_bundle`. For an expired, self-signed or otherwise broken
  certificate, see [Sites with a broken certificate](#sites-with-a-broken-certificate).
- A site that stops answering in the middle of a crawl, for longer than `max_host_outage`,
  ends the run with exit code 1 and "run the same command later". The `.partial` capture
  keeps its queue: run the same command when the site is back, and the crawl continues in
  the same capture with the URLs that were left. A run that saves no new page because the
  site is still silent finishes the capture as `partial` (exit code 3), and
  `coverage.unreachable_hosts` names the host.
- A site that starts to refuse requests stops the crawl with exit code 7: see
  [Sites that block your network](#sites-that-block-your-network). When a limit ends such a
  crawl first, the capture is `partial` and `coverage.blocked_hosts` names the host.

### Sites with a broken certificate

Old sites that nobody maintains often keep serving pages after their certificate has
expired. Detection checks the certificate and stops with `tls_error`, saying why:

```text
https://old.example.org/  [tls_error]
  the TLS connection failed: the certificate is not trusted or the handshake broke; ...
  the certificate: certificate has expired; to save the site anyway, detect it again with --no-tls-verify: ...
```

To save the site anyway, make the project with `--no-tls-verify`:

```bash
maruvan project new old.example.org --no-tls-verify --policy recommended -o old-site/project.yaml
```

The project gets `network.tls_verify: false` with a comment that names the problem and the
date. Validation and every run warn about it, and the manifest records `tls_verify: false`:
without the check, the capture cannot prove that it came from the real site. With a list of
links (`--from-file`), only the sites whose certificate fails the check get the setting. To
turn the check off in an existing project, add the setting by hand:

```yaml
network:
  tls_verify: false
```

### Sites that block your network

Some sites refuse requests from some networks or countries: detection says `blocked` or
`unreachable`. Detect the site through a proxy you trust, and make the project the same
way: the project keeps the proxy in `network.proxy`, and the capture goes through it too.

```bash
maruvan detect example.org --proxy socks5://127.0.0.1:1080
maruvan project new example.org --proxy socks5://127.0.0.1:1080 --policy recommended -o example/project.yaml
```

A proxy URL with a password does not go into the project: it gets
`proxy: ${MARUVAN_PROXY}`, and you set `MARUVAN_PROXY` before the run. See
[Through a proxy](../reference/cli.md#through-a-proxy).

A capture that meets such a refusal stops with exit code 7 and a message that suggests a
proxy, instead of saving "access denied" pages (since 0.2). A site refuses
you when:

- the first page answers 403 or 451, or `robots.txt` does. Nothing is saved. When only
  `robots.txt` is refused and the site itself opens, set `network.robots_policy: ignore`;
- pages that opened at first are refused later. After ten refusals in a row the crawl asks
  again for pages it already has. When they are refused too, it stops, and the `.partial`
  capture keeps its queue: run the same command later or through a proxy, and the crawl goes
  on with the URLs that are left. A changed proxy does not start a new capture.

Pages that are closed one by one do not stop a crawl: their 403 is saved as the answer of
the site. A page that asks for a login (401) as the first page is exit code 4.

Use a proxy only where you may. Maruvan never looks for one and never changes the network by
itself.

## Crawl a website in a browser: `web.site.browser`

Since 0.6. Some sites send an almost empty page, and a script fills it. A crawl over HTTP saves
such pages without text and finds no links on them. `web.site.browser` opens every page in a tab
of a real browser, waits until it is quiet, scrolls it and follows the links that it shows then.

It needs the optional `browser` extra (Playwright) and a browser, as
[`web.page.browser`](#record-pages-in-a-browser-webpagebrowser) does.

### Is it a JavaScript site?

`maruvan detect` tells by the page that it reads anyway, without more requests. A page counts as
built by JavaScript when it has less than 250 characters of text and one of these signs:

- a container that a framework fills, such as `<div id="root">` or `<app-root>`;
- a `<noscript>` that asks to turn JavaScript on;
- scripts of a bundler and no links at all.

Then the candidate has `rendering: javascript` in `attributes`. The check may be wrong: when the pages of
a saved site have no text in `maruvan view --static`, crawl it in the browser.

### A project file

```yaml
maruvan: "1.0"
kind: project
name: example-app
title: Example application
description: The public part of app.example.org, built by JavaScript.
target:
  url: https://app.example.org/
  type: website
  scope: site
strategy:
  id: web.site.browser
  options:
    max_pages: 500
    expand_selectors: ["button.show-more"]
```

The rules of the crawl are those of `web.site.http`: [scope](#scope), `include` and `exclude`,
sitemaps, [robots.txt](#robotstxt-and-politeness), [guards against traps](#traps-and-noise),
[`goal`](#content-first-goal-and-priority) and limits. All options:
[strategy reference](../reference/strategies.md#websitebrowser).

### Options that matter

- `concurrency` (default 2, up to 4): tabs open at the same time.
- `wait_timeout` (30 s), `autoscroll`, `scroll_timeout` (20 s), `expand_selectors`, `play_media`,
  `viewport`, `headful`, `browser` and `profile` do what they do in
  [`web.page.browser`](#options-that-matter-2), for every page. Without `autoscroll` a crawl is
  faster and misses what appears on scroll.
- `hash_routes` (on by default): addresses such as `/#/about` and `/#!/news` are pages of their
  own. An ordinary anchor, such as `/about#team`, never is.
- `remote_encoding`, `escaped_fragment` and `continue_partial` of `web.site.http` do not exist here.

### How it goes

- **Pages come from the browser, files over HTTP.** Documents, archives, large files, sitemaps and
  `robots.txt` are downloaded as in `web.site.http`, with the cookies that the browser got.
- **`per_host_rps` counts pages**, not the images and scripts that a page loads: the browser asks for
  those as for any visitor, and takes what it has from its cache. `robots_policy: all` applies the
  rules to them too, but turns this cache off, so the site gets more requests.
- **A page loads what it wants**, also what the project excludes. Such a file is requested but not
  saved, and `logs/skipped.tsv` names it.
- Images for other screens and fonts that the browser did not need are fetched over HTTP, so that the copy
  also works in a window of another size. `requisites_depth: 0` turns this off.
- A redirect, also by a script, is judged by the rules of the project. When they do not let its target in, the
  target is not saved, although the browser has opened it.
- An answer is written once, however many pages use it.
- **A file that the browser did not get whole** is fetched again over HTTP. If it does not come whole then either,
  it is [named and not saved](#robotstxt-and-politeness).

An interrupted crawl continues: the pages that were open at that moment are opened again. When the
browser crashes, it is started again.

### What you get

The same as [over HTTP](#what-you-get), and `raw/browser/pages.jsonl` with the title, language and
text that each page showed. The search, `maruvan view` and the comparison of captures use that text. In
`maruvan view` the scripts of a page run again and get their answers from the capture, also those to
a POST request.

The `notes` of a page (`extra.notes` of its entity) say what went wrong: `wait_timeout` (it did not become
quiet in time), `scroll_timeout`, `not_shown` (its script left it at once: the text is that of the HTML),
`keeps_moving`, `stopped`, `crashed`.

### Limits

- A page takes 2 to 5 seconds in a tab: 10,000 pages are three to seven hours with two tabs. For a site
  that shows its content without JavaScript, `web.site.http` saves the same much faster.
- A crawl that a limit stopped is finished as `partial`, and the next run starts from the beginning.
- Every capture is a full one. A run with `--incremental` says so and makes a full capture too.
- What appears only after typing, after a click that is not in `expand_selectors`, or in a closed
  shadow tree is not saved. An endless feed is scrolled for `scroll_timeout` seconds.
- It does not solve a CAPTCHA or pass a bot check. It warns when a site shows one.
- For more than about 10,000 pages see [Browsertrix Crawler](#crawl-a-large-site-with-browsertrix-crawler-websitebrowsertrix).

## Crawl a large site with Browsertrix Crawler: `web.site.browsertrix`

Since 0.7. Browsertrix Crawler is the crawler of the Webrecorder project, for sites that are large or hard to
save: tens of thousands of pages built by JavaScript, videos, endless feeds. Maruvan runs it in a container,
gives it the rules of your project and makes an ordinary capture from what it saves.

For a site without JavaScript, `web.site.http` saves the same in a fraction of the time. For a smaller JavaScript
site, take [`web.site.browser`](#crawl-a-website-in-a-browser-websitebrowser): it needs no container.

### Setup

1. Install [Docker](https://docs.docker.com/get-started/get-docker/) or [Podman](https://podman.io/docs/installation)
   and start it. Maruvan does neither for you.
2. Download the crawler. Its image takes about 1 GB to download and about 3 GB on the disk, so Maruvan asks first:

   ```bash
   maruvan tools install browsertrix-crawler
   ```

3. Check that everything is ready:

   ```bash
   maruvan tools status browsertrix-crawler
   ```

Maruvan takes Docker if it runs, and else Podman. To choose another one, set `MARUVAN_CONTAINER_ENGINE` to
`docker`, `podman` or a path. Without an engine or the image, `maruvan run` exits with code 4. A capture never
downloads the image by itself.

The image is fixed by its checksum, and Browsertrix Crawler (AGPL-3.0) stays a program of its own. The container
sees only the working folder of the capture: no other files, no variables and no passwords of yours.

### A project file

```yaml
maruvan: "1.0"
kind: project
name: example-portal
title: Example portal
description: The public portal of example.org, built by JavaScript.
target:
  url: https://portal.example.org/
  type: website
  scope: site
strategy:
  id: web.site.browsertrix
  options:
    max_pages: 50000
    max_bytes: 50GB
    max_duration: 3d
    concurrency: 4
```

[Scope](#scope), `seeds`, `include` and `exclude`, sitemaps, [ignore sets](#traps-and-noise),
[crawl profiles](#sites-of-a-content-management-system) and the limits mean the same as in `web.site.http`. All
options: [strategy reference](../reference/strategies.md#websitebrowsertrix).

### Options that matter

- `concurrency` (default 2, up to 8): browser windows that work at the same time. Each one needs memory: if the
  container is killed, give the engine more of it or lower this number.
- `behaviors`: what is done on a page. By default it plays video and audio, fetches the images for other screens,
  scrolls, and takes the steps that the crawler knows for social networks. `autoclick` also clicks what may open
  something; it is off, because a click may do more than that.
- `behavior_timeout` (90 s), `page_timeout` (90 s), `wait_after_load`: how long a page may take.
- `hash_routes` (off by default): addresses such as `/#/about` are pages of their own. It is on by itself when the
  start URL is such an address.
- `block_ads`: do not load advertising.
- `include` and `exclude` are checked before the run: a few things that Python can read in an expression, such as
  `a++` or `(?>…)`, the crawler cannot, and the project is refused with a message.

### How it goes

- **Speed.** Every window waits after a page, so that all of them together open `per_host_rps` pages a second at
  most. When `robots.txt` asks for a longer `Crawl-delay`, one window works with that pause. The pause is a whole number
  of seconds, rounded up. Images and scripts of a page are not counted, and the crawler asks for most pages twice: first to
  see whether it is a page or a file, then in the browser. Other captures that Maruvan runs at the same time do not wait
  for this one.
- **robots.txt** is followed for pages. With `robots_policy: ignore` it is not read.
- **Refusals.** After 20 answers 429 or 503 in five minutes the run stops with exit code 7. A capture where not one
  page could be opened is not kept.
- **After an interruption** the same command goes on from the queue, which is saved every minute. An interrupted
  capture takes new values of `concurrency`, `max_bytes` and `max_duration`.
- **Files that did not come whole** are not in the capture, and the crawler does not ask for them again. A warning
  gives their number and names a few, `coverage.skipped` has them by reason, and the log of the crawler in
  `logs/browsertrix-crawler.log` names all. The reason `unfinished` may also be an answer that never ends, such as
  that of a chat on the page.
- **The proxy** of the project works too, also one on your computer: `localhost` in `network.proxy` becomes the name
  that leads out of the container.
- **The [bandwidth limit](large-captures.md#leave-some-of-the-line-free)** of your computer holds for the crawler on macOS
  and Windows. On Linux it does not, and a warning says so.

### What you get

The same as [over HTTP](#what-you-get): WARC files with an index in `web/`, pages and documents as entities. The title
and the text are those that the browser showed after scrolling. The WARC files are as the crawler wrote them. Its
lists of pages, the list of the addresses it left out and its settings are in `raw/browsertrix-crawler/`.

### Limits

- **No login.** The crawler writes all cookies into the WARC files, so Maruvan gives it none of yours. For a site
  behind a login, use `web.site.browser` with a [browser profile](logins-and-certificates.md).
- **Certificates.** Maruvan checks the certificate of the start URL. The crawler itself does not check any.
- **Your own network.** A page of a public site cannot make the browser open addresses of your computer or your
  network. The crawler fetches a few images without the browser, and a name on the internet may lead to such an address. If an
  answer from there got into the capture, a warning says so: look at it before you share the capture.
- **Your own computer** is not `localhost` in the container. With Docker Desktop, use
  `http://host.docker.internal:PORT/`.
- A project with `robots_policy: all`, `network.headers`, `mask_headers`, `mask_cookies: always`, `bind_address` or
  `ip_family: ipv6` is refused, because the crawler cannot do it.
- There is no `goal`, no `max_file_bytes`, no screenshots and no incremental captures.
- It does not solve a CAPTCHA or pass a bot check.

## Record pages in a browser: `web.page.browser`

### Setup

The strategy needs the optional `browser` extra (Playwright) and a browser. It uses an
installed Chrome, then Edge, then Chromium for Playwright, and never downloads a browser by
itself. Without them the strategy stays listed and says what to install. See
[installation](../getting-started/installation.md).

### A project file

```yaml
maruvan: "1.0"
kind: project
name: example-dashboard
title: Example dashboard
description: The public dashboard of example.org, rendered by JavaScript.
target:
  url: https://example.org/dashboard
  type: web.page
  scope: page
strategy:
  id: web.page.browser
  options:
    urls:
      - https://example.org/dashboard/regions
    viewport: 1920x1080
    pdf: true
    expand_selectors: ["button.show-more"]
```

All options: [strategy reference](../reference/strategies.md#webpagebrowser).

### Options that matter

- `urls`: more pages of the same capture besides the target URL. An address such as `/#/about` or
  `/#!/news` is a page of its own, here and in `target.url`; an ordinary anchor, such as `/about#team`, is
  dropped. `web.site.http` cannot open such a page: a project that asks it to gets a warning.
- `wait_timeout` (default 30 s): how long to wait for the load and a quiet network.
- `autoscroll` and `scroll_timeout`: scroll down until the page stops growing.
- `expand_selectors`: CSS selectors of "show more" buttons, clicked until nothing new
  appears.
- `play_media` (on by default): starts video and audio so their files are saved whole.
- `viewport`: `desktop` (1366x768), `mobile` or `WIDTHxHEIGHT`.
- `screenshot` (on by default): a full-page PNG and a WebP thumbnail.
- `pdf`: a PDF of each page; works only in a headless browser.
- `dom_snapshot`: the rendered DOM as one HTML file, without scripts.
- `headful`: shows the browser window.
- `browser`: `auto`, `chrome`, `msedge` or `chromium`.
- `profile`: a browser profile with a login, `browser_profile:NAME`. The project must also
  list it in `credentials`. See [logins](logins-and-certificates.md#browser-profiles).

Every response the browser receives is written to WARC as it arrives. Bodies come
decoded, so `Content-Encoding` is dropped from the recorded headers. Partial ranges of
media and very large bodies are fetched again over HTTP and cut at `max_file_bytes`
([ADR-0017](../adr/0017-browser-recording.md)). So are files that the browser did not get whole. What does not
come whole then either is not saved, and a warning names it. `robots.txt` and the per-host rate limit
apply as for `web.site.http`.

### What you get

```
data/
├── web/                         WARC with the WACZ layout, as above
├── screenshots/<n>.png          full-page screenshot
├── screenshots/<n>.thumb.webp   thumbnail
├── files/<n>.pdf                with pdf: true
├── files/<n>.html               with dom_snapshot: true
├── raw/browser/pages.jsonl      title, language and text of each page as on the screen
└── normalized/entities.jsonl.gz
```

### Limits

- It saves the listed pages only and follows no links. For a whole site, use
  [`web.site.browser`](#crawl-a-website-in-a-browser-websitebrowser), or `web.site.http` with the key
  pages recorded in the browser as a second project.
- It is not resumable: an interrupted capture starts again.

## A WordPress site as data: `cms.wordpress.api`

`cms.wordpress.api` saves the content of a WordPress site through its REST API: posts,
pages, comments, media files, authors, categories and tags. You get the data without
duplicates from date and tag archives, but not the look of the pages. For both, use
[`cms.wordpress.hybrid`](#data-and-a-web-copy-cmswordpresshybrid).

Detection marks WordPress sites as `website.wordpress`. When the REST API answers, the
candidate has counts of posts, pages and media, and this strategy is recommended.

```yaml
maruvan: "1.0"
kind: project
name: example-blog-api
title: "Example blog: WordPress data"
description: Posts, pages, comments and images of the blog through the WordPress REST API.
target:
  url: https://blog.example.org/
  type: website.wordpress
  scope: site
strategy:
  id: cms.wordpress.api
  options:
    media_types: ["image/*"]
```

The strategy runs the external tool **wparc** (MIT). Install it and check that Maruvan finds
it:

```bash
maruvan tools install wparc
```

(or `uv tool install wparc==1.0.10` on your own)

```bash
maruvan tools status wparc
```

Without wparc the strategy is marked unavailable and `maruvan run` exits with code 4.

Options that matter:

- `download_media` (on by default): download the media files the API lists.
- `media_types`: MIME types of the media files to keep, as glob patterns such as `image/*`.
  Empty downloads all.
- `page_size`, `timeout`, `retry_count`: how wparc reads the API.
- `workers`: API routes read in parallel (wparc 1.0.10 or later), never more than
  `network.per_host_connections`.
- `app_password`: a WordPress application password for data that is closed to anonymous
  readers; see [logins](logins-and-certificates.md#wordpress-application-passwords).

What you get:

```
data/
├── raw/wparc/<host>/data/…      JSONL of every public route, as wparc writes it
├── files/…                      media files in the structure of their URL paths
└── normalized/entities.jsonl.gz posts, pages, comments, media, authors and terms;
                                 the HTML of posts is sanitized for the HTML view
```

`maruvan serve` opens such a capture as [posts and pages](interface.md#read-a-blog).

Limits:

- WordPress must live at the root of the site on the default port. A blog in a subfolder
  is not applicable; save it with `web.site.http`.
- wparc 1.0.8 cannot slow down to `network.per_host_rps`; the dry run warns. Newer wparc
  versions get the rate limit.
- wparc before 1.0.10 never leaves a route that gives the same list for every page, such as
  `/pll/v1/languages` of the Polylang plugin. Maruvan notices it, stops the capture with
  exit code 4 and names the route; update wparc (`maruvan tools update wparc`) and run the
  project again.
- wparc 1.0.9 is not accepted: it ignores the login that Maruvan gives it.
- Routes that answer 401 or 403 are not public and are skipped. Other failed routes and
  media files that were not saved make the capture partial (exit code 3).
- wparc stops reading a list at an empty page, also when more pages follow. WordPress gives such
  a page when a visitor may read none of its records, for example the files of drafts. The
  records after it are not in the capture, so it is partial and names the route and the page (since
  0.5): `wparc stopped before the last page of /wp/v2/media (page 2 of 5)`. Running the project again
  does not help; a login (`app_password`) of an account that may read these records does.
- `robots.txt` does not apply to an API ([ADR-0006](../adr/0006-robots-policy.md)).

Options: [reference](../reference/strategies.md#cmswordpressapi).

### Save the blog again

Run the same project again and Maruvan makes a new capture, compares it with the earlier ones and
says what changed (since 0.5):

```text
since the last capture: 12 new, 3 changed, 2 gone
```

[`maruvan captures diff NAME`](../reference/cli.md#maruvan-captures-diff) lists them, and with `--text`
shows the words that changed.

That a record is not in the lists of the site does not mean that it was deleted: WordPress leaves out
what a visitor may not read, such as the files of a draft, and says nothing about it. So Maruvan asks the
site about every post, page, file, comment, author, category and tag that an earlier capture had and
this one does not have. The questions and the answers are in `data/api/`. A record is *gone* when the site
answers without it and does not count it. These do not count as deleted:

- records that the site counts but does not show: they are closed to visitors;
- records of a route that is closed or failed, and those for which the site gave no clear answer. The
  capture warns, and the next one asks again;
- records that the site still shows although its list did not have them. The capture lacks them, so
  it is partial (exit code 3); run the project again.

A post that was moved to the drafts or to the trash is gone for Maruvan, because a visitor
cannot see it. So is an author whose last public post is deleted. When it is published again, it is back.

### Save only what changed on the blog

Since 0.5 a run can leave out the records and media files that did not change:

```bash
maruvan run NAME --incremental
```

In the interface it is the button **Save only what changed**. The run reads all lists of the site again, as
a full capture does, because only a whole list tells what is not there any more; they stay in
`raw/wparc/`. Two things are saved only when they are new or changed:

- **Media files.** A file is not downloaded when the list says the same of it as when it was saved:
  address, title and texts, dates, author, type, size in bytes and in pixels. The other fields do not count, because
  plugins such as Yoast SEO change them in the records of all files with every update.
- **Records**: posts, pages, comments, authors, categories and tags. A post is saved again when anything
  that you can read in it is different, also the name of its author.

`unchanged` in `coverage.media` of the manifest says how many files were not downloaded. The viewers and the
HTML view show the whole blog, with the pictures from the captures that have them.

- A file that was put at the same address without a change of its record is not noticed. A full capture
  finds it, so make one from time to time.
- A file that the site did not give is asked for again in every capture.
- With another login the capture is full: another reader may see other records.

An incremental capture needs the captures before it, back to the last full one. `maruvan captures delete`
does not delete those without it. See
[incremental captures](../concepts/capture-package.md#incremental-captures) and
[when a run makes a full capture](../reference/cli.md#only-what-changed).

## Data and a web copy: `cms.wordpress.hybrid`

Since 0.7. `cms.wordpress.hybrid` makes one capture in two steps. First it saves the data, as
[`cms.wordpress.api`](#a-wordpress-site-as-data-cmswordpressapi) does, with the same options and the same
tool wparc. Then it opens the page of every post and page by the address that the API gives, and the home
page, and saves each with its pictures, styles and scripts. It follows no other links, so the archives by
date, by tag and by page number, which show the same posts again, are not in the way.

```yaml
maruvan: "1.0"
kind: project
name: example-blog
title: "Example blog"
description: Posts, comments and images of the blog, and a web copy of every post.
target:
  url: https://blog.example.org/
  type: website.wordpress
  scope: site
strategy:
  id: cms.wordpress.hybrid
  options:
    web_include: [posts, pages, home, categories]
```

Options of the web copy:

- `web_include`: what to save, out of `posts`, `pages`, `home`, `categories`, `tags` and `authors`. The
  default is the first three.
- `taxonomy_pagination`: save all numbered pages of the archives in `web_include`, not only the first.
- `web_renderer`: `http` by default; `browser` for a site that shows its text only after its scripts ran.
  That needs [what `web.site.browser` needs](#crawl-a-website-in-a-browser-websitebrowser) and is about ten
  times slower.
- `skip_types`: files of pages to leave out, such as `video`.
- `max_pages` (50,000), `max_bytes` (20 GB), `max_duration` (24 hours) and `max_file_bytes` (500 MB): limits
  of the web copy. The data of the API do not count.

In the capture, `data/web/` is the web copy and the rest is as in `cms.wordpress.api`. A post or a page has the
address of its web copy in `extra.web_copy`. The pages of the web copy are not listed as items of their own:
the search and the history know the posts. `maruvan serve` opens the capture as
[posts and pages](interface.md#read-a-blog), and **Open the web version** in a post shows it
as it looked.

Good to know:

- It takes longer than the data alone: with two requests a second, 10,000 posts need an hour and a half and the
  files of the pages. `maruvan run --dry-run` shows the number of pages in `estimate.web_pages`.
- Pictures are in the capture twice, as files and in the web copy. `download_media: false` leaves the
  files out.
- `robots.txt` counts for the pages, not for the API. Posts that it closes have data and no web copy.
- A post or a page whose page did not open makes the capture partial (exit code 3). `coverage.web.missing` in
  `maruvan.json` counts the reasons, and `data/web/logs/` has the addresses.
- Some plugins send a post to another site. Such a page is not saved and counts as `other_site`. A draft
  that only a login shows has no page either.
- When the API answers and the site refuses its pages, the data stay. Run the same command later: it asks
  only for the pages. If they are refused again, the capture is closed as partial with the data.
- With `--incremental`, pages that did not change are not saved again, unless `web_renderer` is
  `browser`.

Options: [reference](../reference/strategies.md#cmswordpresshybrid).

## Related

- [Logins and client certificates](logins-and-certificates.md)
- [Interrupted and large captures](large-captures.md)
- [Export](export.md)
- [Project file: `network`](../reference/project-file.md#network)
- [Strategy catalog, sections 1.1–1.3](../03-strategies.md) (in Russian)
- [ADR-0005: browser crawling](../adr/0005-browser-crawling.md),
  [ADR-0017: browser recording](../adr/0017-browser-recording.md)
