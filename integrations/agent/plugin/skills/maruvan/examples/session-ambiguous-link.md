# Example session: a link with several options

**User:** Archive https://wiki.example.org/wiki/Main_Page

**Agent:**

```bash
maruvan detect https://wiki.example.org/wiki/Main_Page --json
```

```json
{"candidates": [
  {"resource_type": "web.page", "scope": "page", "title": "Main Page",
   "strategies": [{"strategy_id": "web.site.http", "recommended": true},
                  {"strategy_id": "web.page.browser", "recommended": false}]},
  {"resource_type": "website.mediawiki", "scope": "site", "title": "Example Wiki",
   "estimate": {"pages": 5400},
   "strategies": [{"strategy_id": "wiki.mediawiki.api", "recommended": true},
                  {"strategy_id": "web.site.http", "recommended": false}]}]}
```

The agent does **not** pick one itself. It asks:

**Agent:** This link is the main page of a MediaWiki wiki with about 5,400 pages. What
should I save?

1. **The whole wiki through its API** (`wiki.mediawiki.api`, recommended): page sources
   with their history, uploaded files and an XML dump that MediaWiki can import. Best for
   preservation. Does not keep the look of the pages.
2. **The whole wiki as a web copy** (`web.site.http`): pages as visitors see them,
   replayable in ReplayWeb.page, without sources or history.
3. **Only this page**: an HTTP copy, or a browser recording with a screenshot.

**User:** The first, but only the current version of each page.

**Agent** writes the project with the choice pinned and the option set, then validates and
runs the dry run before asking for confirmation:

```bash
maruvan project new https://wiki.example.org/wiki/Main_Page --strategy wiki.mediawiki.api --scope site --set history=false -o ~/maruvan-projects/example-wiki/project.yaml --json
maruvan project validate ~/maruvan-projects/example-wiki/project.yaml --json
maruvan run ~/maruvan-projects/example-wiki/project.yaml --dry-run --json
```

From here the session goes on as in [session-website.md](session-website.md): show the
plan, get a yes, run in the background, report.

## Same pattern elsewhere

- A Telegram post link (`t.me/name/123`): the whole channel or a date range? Single posts
  have no strategy of their own.
- A deep link into a site: this page only, or the whole site?
- `maruvan project new` without `--strategy` exited with code 2: show the options it listed
  and ask.
