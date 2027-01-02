# Websites and web pages

Four built-in strategies save web content, and `cms.wordpress.api` and `cms.wordpress.hybrid` are for
WordPress sites. Check that they are installed in `maruvan describe --json` and read their
`options_schema` for the exact options.

| Strategy | What it does | Choose it for |
|---|---|---|
| `web.site.http` | HTTP crawl without JavaScript; follows links within a scope; resumable | Sites, blogs, documentation, news sections, anything that renders without scripts |
| `web.site.browser` | The same crawl in a real browser: every page is opened, runs its scripts and is scrolled; resumable; about ten times slower | Sites that JavaScript builds, whole sites behind the user's own login that need JavaScript |
| `web.site.browsertrix` | The same crawl by Browsertrix Crawler in a container of Docker or Podman; resumable; no login | JavaScript sites with more than about 10,000 pages, or with many videos, when the user has Docker or Podman |
| `web.page.browser` | Records pages in a real browser: JavaScript content, lazy loading, scrolling, a screenshot, optionally PDF; does not follow links | Single pages built by scripts, pages behind the user's own login, when the user wants a screenshot |

All four write WARC with a WACZ layout under `data/web/`; export with `--format wacz` to open the
capture in ReplayWeb.page.

## What detection returns

- A root URL (`https://example.org/`) gives a `website` candidate with scope `site`. Three strategies
  apply to every website: see [HTTP or browser](#http-or-browser).
- A deep link (`https://example.org/news/2024/item`) gives a `web.page` candidate with scope
  `page` first, then the site. Both strategies may apply to the page. Ask the user two things:
  the page only, the section under it (`--scope section`) or the whole site, and HTTP copy or
  browser.
- A recognized platform gives a more specific type, such as `website.wordpress` or
  `website.mediawiki`. Generic web strategies still apply to it, and a platform strategy may
  apply too when it is installed: show both and ask (see [wikis.md](wikis.md)). If the
  candidate lists a strategy that is not installed, say so; offer the web copy instead.

## HTTP or browser

`web.site.http` and `web.site.browser` apply to every website, so ask which one to use, with
the recommended one first:

- Usually `web.site.http` is recommended. It saves a site that shows its content without JavaScript
  just as well, in a tenth of the time.
- When the candidate has `rendering: javascript` in `attributes`, `web.site.browser` is recommended:
  over HTTP the pages would be saved without text and links. `evidence` says how it was recognized.
- The browser takes 2 to 5 seconds for a page. Name the time of both from `duration_s`, or for a
  site of more than about 10,000 pages say that the browser needs days, and name `web.site.browsertrix`.
- The user's words may settle it: "fast", "only the texts" and "all the PDFs" of an ordinary site
  need no browser; "it is empty without JavaScript" or "scroll everything" does. Say which one
  follows and why.

The rules of a crawl (scope, caps, `goal`, robots.txt) are the same for both. `web.site.browser` has no
`continue_partial` and makes no incremental captures.

`web.site.browsertrix` runs in a container. Offer it for a large JavaScript site, not for an ordinary one:

- `maruvan tools status browsertrix-crawler --json` says whether Docker or Podman runs and the image is there. Installing and
  starting Docker is for the user.
- The image is about 1 GB to download and 3 GB on the disk. Say so and ask. Only on a yes run
  `maruvan tools install browsertrix-crawler --yes`.
- It has no login, no `goal` and no incremental captures, and it does not check certificates. A project with
  `robots_policy: all`, `network.headers` or `mask_headers` is refused with the reason: then take `web.site.browser`.
- When a warning says that the capture has answers of the user's own network, tell the user before the capture is shared.

## Broken certificates

A detection result with `tls_problem` means the site's certificate failed the check:
`certificate has expired`, `self-signed certificate`, a certificate for another name, or an
unknown CA. `availability` is then tls_error and there are no candidates. Old sites that nobody maintains often look like this, and they are often the
ones worth saving.

- Tell the user the problem in plain words and what turning the check off means: the
  capture cannot prove that it came from the real site, and the manifest records
  `tls_verify: false`. Ask whether to save the site anyway, and wait for the answer. Never
  add `--no-tls-verify` on your own.
- On a yes, detect again and write the project with the flag:

  ```bash
  maruvan detect URL --no-tls-verify --json
  maruvan project new URL --no-tls-verify --name NAME -o DIR/project.yaml --json
  ```

  The result has `tls_verify: false` and candidates; the project gets
  `network.tls_verify: false`. Validation and the dry run warn about it: pass the warning on
  in the plan.
- For a site of a private CA (a corporate network), offer `network.ca_bundle` instead.
- A TLS error without `tls_problem` is not a certificate problem (the site may support only
  old versions of TLS): the flag does not help. Report it.
- `connection_lost: true` with `unreachable` means that the site dropped the connection twice.
  It says nothing about the certificate, so never offer `--no-tls-verify` for it. Detect the
  link once more a little later; if it is dropped again, tell the user and offer to try later
  or from another network.

## Sites that block the network

`blocked` or `unreachable` in detection, or exit code 7 of a run whose message names
`network.proxy`, may mean the site refuses your network or country. Say so and ask whether
the user has a proxy to use. Never pick a proxy yourself. With the proxy the user gives,
detect and write the project through it:

```bash
maruvan detect URL --proxy PROXY_URL --json
maruvan project new URL --proxy PROXY_URL --name NAME -o DIR/project.yaml --json
```

The project keeps the proxy in `network.proxy`. A proxy URL with a password is written as
`${MARUVAN_PROXY}`: tell the user to set `MARUVAN_PROXY` before the run.

When a crawl was refused halfway, set `network.proxy` in the same project instead of making
a new one: the partial capture is kept and goes on with the URLs that are left. Without a
proxy, run the same command later. Do not retry in a loop.

## WordPress

A WordPress site comes back as `website.wordpress`. When its REST API answers, the candidate
has counts of posts, pages and media in `estimate`, and these strategies apply:

- `cms.wordpress.api` saves posts, pages, comments, media files, authors, categories and
  tags as data through the REST API (with the wparc tool), with entities for the HTML view.
  No duplicates from date and tag archives; the look of pages is not kept.
- `cms.wordpress.hybrid` saves the same data and then a web copy of every post and page, in one capture. It
  opens every post, so it takes longer: the dry run gives the number of pages in `estimate`.
- `web.site.http` saves how the pages look, as a web copy, without the data.

Show them and ask which one the user wants: the data, the data with the look, or the look only.
Things to know:

- Both `cms.wordpress.*` strategies need the external tool wparc (`requires`). Check it with
  `maruvan tools status wparc --json`. If it is missing, detection warns and the run exits
  with code 4 and an install hint. Pass the hint to the user and offer the web copy with
  `web.site.http` as the alternative that works without wparc; do not install it yourself
  unless the user asks. When they ask, `maruvan tools install wparc` shows the plan and
  exits with code 2; run it again with `--yes` only after the user agrees to that plan.
- WordPress must live at the site root on the default port: the target is
  `https://example.org/`. A blog in a subfolder or on another port is not applicable; offer
  the web copy.
- `cms.wordpress.hybrid` has the options of `cms.wordpress.api` and `web_include` (`posts`, `pages`, `home` by
  default; `categories`, `tags` and `authors` too), `web_renderer` (`http`, or `browser` for a site that
  JavaScript builds) and the limits `max_pages` and `max_bytes` of the web copy. Exit code 3 may
  mean posts without a web copy, counted with the reasons in `coverage`; their data is saved. When the site refuses the pages,
  run the same command later: it asks for the pages only.
- Options: `download_media` (on by default), `media_types` to keep only some files (for
  example `image/*`), `page_size`, `workers`. Example:
  [../examples/projects/wordpress.yaml](../examples/projects/wordpress.yaml).
- wparc 1.0.8 cannot slow down to `per_host_rps`: the dry run warns. Pass the warning on
  before asking for confirmation.
- wparc before 1.0.10 cannot finish a site with a route that gives the same list for every
  page (the Polylang plugin does): the run stops with exit code 4 and names the route. The
  user has to update wparc (`maruvan tools update wparc`, with the same plan and `--yes` as
  the install), or offer the web copy.
- Routes closed to anonymous readers (HTTP 401 or 403) are skipped and listed in
  `coverage`. Exit code 3 means some routes failed or media files were not saved.
- Closed data with the user's own account needs a WordPress application password: see
  [credentials.md](credentials.md).
- To update a saved site, `maruvan run NAME --incremental` reads all lists again, but downloads only
  media files that are new or changed. `unchanged` in `coverage.media` counts the others; do not
  report them as missing. The capture needs the ones before it.

## Scope and size

`web.site.http` has a `scope` option (page, prefix, host, domain, or auto from the target)
and caps such as `max_pages`, `max_bytes`, `max_duration` and `max_depth`, plus `include` and
`exclude` URL patterns. Use them to keep a crawl to what the user wants: one section of a
site is a `prefix` scope with the section URL as the target. `maruvan project new URL --scope section`
writes it, with an exact `include` for an address without a slash at the end, such as
`https://example.org/owner/project`.

The dry run of a crawl cannot know the final page count. When the site is large or the size
is unknown, say so, write caps into the project and name them in the plan. Typical signs of a big
site: a news portal, a forum, an online shop, a catalog with filters, a site with archives
by date.

Choose the caps for the whole job; a `web.site.http` crawl that a cap stopped can still go on:

- A crawl stopped by a cap is finished as `partial` (exit code 3). A new run starts a new
  capture from the first page, unless the project sets `continue_partial: true` and a
  higher cap: then the new capture copies the WARC files of the stopped one, reads them
  back instead of downloading, and crawls only the rest. `max_pages` and `max_bytes` count
  what was read back, so they must be above what the stopped capture has. The dry run
  names the capture under `continues`.
- An interrupted crawl continues with the same options, or with new values of the options
  that `describe` lists under `adjustable_options` of the strategy, such as `max_bytes`
  and `max_duration`: stop the crawl, change the option and run the same command. After a
  change of the address or of any other option (`max_pages`, `exclude`, `goal`) the next run keeps the
  interrupted capture as `.abandoned` and starts a new one from the first page.
- A change of `credentials` stops the next run with exit code 6, and the interrupted capture stays. Ask the
  user: with the old ones back in the project it continues, with `--fresh` a new capture starts.

Before you change an option of an interrupted crawl, read `adjustable_options` of its
strategy. Promise "raise the cap and continue" only for an option listed there. For any
other option tell the user that the progress will not be continued, and ask.

## What the capture is for

`web.site.http` has a `goal` option; check its values in `options_schema`. Listen for what the
user needs and choose it from their words, not from habit:

- the site as it looks, to browse it later: leave the default `replay`;
- the content matters more than the look, and the site is large, slow or may close soon:
  `content` saves everything, but pages and documents first, so a limit or an outage leaves
  more text in the archive;
- only texts and documents, no images or design ("только тексты", "без картинок", "нужны
  документы"): `text` saves pages, frames and documents and skips styles, scripts, images
  and media without requesting them;
- only the HTML pages: `pages`.

Say what the choice costs: with `text` or `pages` the copy opens in a replay viewer without
styles and images; with `content` a crawl stopped early replays worse. When the user's words
fit two goals, ask. The dry run shows the expanded `goal`, `priority` and `accept_types` in
`rules`: name them in the plan. `priority` takes a list of URL classes for a custom order;
use it only when the user asks for one.

## robots.txt

The default `robots_policy` is `pages`: pages that robots.txt disallows are not fetched.
When the start URL itself is disallowed, the dry run warns. Tell the user; the options
`save_disallowed_seeds: true` or `robots_policy: ignore` are set only if the user explicitly
asks for them. A `Crawl-delay` in robots.txt slows the crawl and is reported in the dry run.

## Sites of a CMS or a forum

With `crawl_profile: auto` (the default) the crawl recognizes 23 systems, such as WordPress, 1C-Bitrix and phpBB, from
the first page and does not follow links to logins, editing, searches and printed versions. The dry run has the
profile and its signs in `rules`, under `crawl_profile`: name it in the plan. Links it left out are `profile:ID` in `coverage`.

If the user misses such pages, propose `crawl_profile: none`. If the dry run has no profile because the site answered
with a check for robots or hides its system, and the user knows the system, propose its name. Do not write a profile
of your own (`crawl_profile: NAME.yaml`) unless the user asks for rules that `exclude` cannot say.

## Crawl traps

A crawl that keeps growing (calendars, endless filters, session IDs in URLs) is a trap.
While it runs or after an interruption, inspect the queue (a finished capture has no queue:
the command exits with code 2; read `coverage` in the manifest instead):

```bash
maruvan captures queue NAME --group-by prefix --json
maruvan captures queue NAME --status queued --host HOST --json
```

Show the user the prefixes that grow, propose `exclude` patterns or a lower cap, and apply
them only after they agree. Say what the change costs: `exclude` is not an adjustable
option, so the next run keeps this capture as `.abandoned` and starts a new one from the
first page (see [Scope and size](#scope-and-size)). A crawl that is still running must be
stopped first: a second run of the same project exits with code 6.

The guard can also cut real pages. `max_query_variants` limits the URLs of one path that
differ only in the query, and a site that serves its pages from one script (`item?id=N`)
has more of them than the default allows. The signs: the log says
`trap guard: N URLs of URL with different queries are taken, the next ones are skipped`, and
the queue or `coverage` has many URLs skipped as `trap:query_variants`:

```bash
maruvan captures queue NAME --status skipped --group-by prefix --json
```

Show the user the path and a few of the skipped URLs. If they are pages the user wants,
raise `max_query_variants` and run the same command: the option is adjustable, so an
interrupted crawl continues and queues the URLs it had skipped. A finished capture is not
reopened; there a new run is a new capture.

## In a browser

- `web.page.browser` and `web.site.browser` need the optional browser extra (Playwright) and an
  installed Google Chrome or Microsoft Edge. If `requires` is not met, the strategy warns in detection and
  the run exits with code 4 and an install hint. Pass the hint to the user; do not install
  packages or browsers yourself unless the user asks.
- More pages for the same capture of `web.page.browser` go into the `urls` option.
- A page or a site behind the user's own login uses a browser profile in the `profile` option and in
  `credentials`: see [credentials.md](credentials.md).
- A visible browser window (`headful`) is useful only when the user wants to watch.

## After the run

`run-result.json` and `maruvan captures show NAME --json` give pages, page resources,
bytes and errors. Errors on single URLs are normal for large sites; report their count and
offer to look at them. Exit code 3 (`partial`) means a cap stopped the crawl or a host was
given up: say which, from the message and `coverage`. That capture is finished. Offer to
go on from it: a higher cap and `continue_partial: true` in the project, then a dry run
and a new run, which copies what is saved and downloads only the rest (it needs disk space
for the copy). Without the option a new run crawls again from the first page. To update a saved site, offer
`maruvan run NAME --incremental`: pages that the site says did not change are not downloaded
again, and the capture needs the ones before it. A crawl
interrupted with Ctrl+C or a signal (exit code 130) keeps its queue: the same command
resumes it. Exit code 1 with "the site
stopped answering" keeps the partial capture and its queue: offer to run the same command
later, when the site is back.
