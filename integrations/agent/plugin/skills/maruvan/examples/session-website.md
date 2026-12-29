# Example session: a whole website

Commands are shown with the parts of their JSON output that matter. URLs are examples.

**User:** Save the site https://example.org/ before it gets redesigned.

**Agent** runs `maruvan describe --json` (version matches, `web.site.http` is installed), then:

```bash
maruvan detect https://example.org/ --json
```

```json
{"availability": "available",
 "candidates": [{"resource_type": "website", "scope": "site", "title": "Example",
   "attributes": {},
   "strategies": [{"strategy_id": "web.site.http", "recommended": true},
                  {"strategy_id": "web.site.browser", "recommended": false}]}]}
```

**Agent:** example.org is a regular website, and there are two ways to save all of it:

- **Over HTTP** (`web.site.http`, recommended): pages and their images and styles, without running
  JavaScript. The page shows its content without it, so nothing would be lost, and it is about ten
  times faster.
- **In a browser** (`web.site.browser`): every page is opened, runs its scripts and is scrolled. It is
  for sites whose pages are empty without JavaScript, and takes 2 to 5 seconds for a page.

Which one should I use?

**User:** HTTP.

**Agent** writes the project and estimates the size:

```bash
mkdir -p ~/maruvan-projects/example-org
maruvan project new https://example.org/ --strategy web.site.http --name example-org -o ~/maruvan-projects/example-org/project.yaml --json
maruvan project validate ~/maruvan-projects/example-org/project.yaml --json
maruvan run ~/maruvan-projects/example-org/project.yaml --dry-run --json
```

```json
{"exit_code": 0,
 "plan": {"project": "example-org", "strategy": "web.site.http",
   "estimate": {"pages": null, "bytes": null},
   "warnings": ["robots.txt asks for Crawl-delay 2 s: about 30 requests per minute to this host"]}}
```

**Agent:** Plan for example.org:

- HTTP crawl of the whole site, nothing downloaded yet.
- The page count is unknown before the crawl. The default caps stop it at 10,000 pages,
  5 GB or 12 hours, whichever comes first.
- robots.txt asks for a 2-second delay, so about 30 pages a minute: a site of 2,000 pages
  takes over an hour.
- The package goes to the Maruvan storage; I can export a WACZ file afterwards.

Start the crawl with these limits, or set different ones?

**User:** Go, but stop at 5 GB.

**Agent:** 5 GB is already the cap, so the plan does not change. Starting the crawl in the
background:

```bash
maruvan run ~/maruvan-projects/example-org/project.yaml --json --progress json > ~/maruvan-projects/example-org/run-result.json 2> ~/maruvan-projects/example-org/run-events.jsonl
```

The agent reports milestones from the `progress` events. After the `finished` event (exit
code 0):

```bash
maruvan captures show example-org --json
maruvan export example-org --format wacz -o ~/maruvan-projects/example-org/example-org.wacz --json
```

**Agent:** Done. example.org is saved: 1,842 pages, 6,310 page resources, 1.2 GB,
14 errors (404 on old links). The capture is complete:
`…/storage/…/captures/cap_…`. WACZ file: `~/maruvan-projects/example-org/example-org.wacz`;
open it in ReplayWeb.page to browse the copy.
