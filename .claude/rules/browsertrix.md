---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/browsertrix/*.py"
  - "tests/container_fixture.py"
  - "tests/test_web_site_browsertrix.py"
---

# Browsertrix Crawler (`web.site.browsertrix`)

ADR-0068. The crawler runs in a container; how that works is in `plugins-and-tools.md`.

## The parts

- `settings.py`: `Planner` is the crawl of `web.site.http` in its dry run, so a change of the scope or the ignore sets there holds here
  too. `settings` makes the file of the crawler, `arguments` what may change between two runs. `refuse` names
  what the crawler cannot do: a new field of `network` has to work here or be refused, never be left out.
- `expressions.py`: an expression of Python as one of JavaScript. What has no counterpart is a `ValueError`, which the options
  show when the project is checked.
- `strategy.py`: one run. `plan.json`, `settings.yaml` and `end.json` in `.tmp/browsertrix/` say how far a capture came.
- `result.py`: the WARC files move to `data/web/archive/` as they are. The index, the pages and the entities come from the code of
  `import.warc` (`local-imports.md`); `WebArchiveEntities` is the normalizer of both.

An option that means the same as in `web.site.http` is taken from there (`_same`), and is in `COMMON`.

## What the crawler does

Seen in the sources of 1.15.6, and with a real 1.15.2 and 1.15.6 on a local site. Look again when the version changes, with the real image, which
needs the user's yes to download:

- `include` widens the scope, so `included` puts the scope and `include` into one expression.
- It makes the expressions of a seed anew for each seed: `excluded` joins them into few.
- A site that answers 403 for every page ends with exit code 0: `Site.refused_start`.
- The arguments go before the same settings in a saved state. That is how `concurrency`, `max_bytes` and `max_duration` change.
- A saved state that a kill cut has no end of line: `Site.saved_state` takes the one before.
- A page that is opened again after a failure has a second line in the list.
- The text after scrolling is in records `urn:textFinal:` of files with `-text-` in the name; the list has the text from before.
- Files for other screens that the browser refuses are fetched through Node, past `--host-resolver-rules`:
  `CrawlState.internal_answers` looks for answers of the user's network after the crawl, and `arguments` leads the names of
  the computer (`HOST_NAMES`) nowhere.
- It writes cookies and tokens into the WARC, so it gets no login and no header of a project.
- `--pageExtraDelay` takes whole seconds only: with a fraction every window ends with a Redis error at its first page.
- A file that the network cuts has no record and is not asked for again: only the log says so. `Site.lost` reads
  `logs/*.log` (one for each run), and `CrawlState.lost` leaves out what has a record after all.
- It asks for each HTML page twice, through Node and in the browser.
- It prints its expressions to the log: they look like addresses and `urlsplit` raises for them (`warc.mask_written_url`).
- Autoscroll leaves a page alone that does not listen to `scroll` and does not grow.
- With a bandwidth limit it goes through the gate (`network.md`) at `maruvan-gate`, a name that `resolver_rules` leaves alone. It knows
  the password of SOCKS5 but none of an HTTP proxy. Not on Linux, where a container does not reach `127.0.0.1` of the computer.
- In the container `localhost` is the container. An address of this computer in `host_overrides` or `proxy` becomes `host-gateway`.
