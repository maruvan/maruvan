# Quickstart

[Русская версия](../ru/getting-started/quickstart.md)

This walk-through saves a small website, checks the result and exports it as a WACZ file.
It takes five steps. You need Maruvan installed: see [Installation](installation.md).

The examples use `https://example.org/`. Use a site you are allowed to archive, and start
with a small one.

## 1. Recognize the resource

```bash
maruvan detect https://example.org/
```

Maruvan makes a few light requests and prints what it found and which strategies can save
it:

```text
https://example.org/  [available]
  1. website (site) — Example Domain  confidence 0.50
     strategy: web.site.http (recommended)
     strategy: web.site.browser
```

A website can be saved in two ways: over HTTP, which is fast, or in a browser, which runs the
scripts of its pages ([which one to choose](../guides/websites.md#which-one-to-choose)).

For a wiki, a Telegram channel, an FTP server or an S3 bucket the candidates and strategies
are different. `maruvan detect` accepts several links at once, plain domains and
`@telegram_names`.

## 2. Create a project

A project describes one export. Draft it from the link, with the recommended strategy:

```bash
maruvan project new https://example.org/ --policy recommended --name example-org -o project.yaml
```

Without `--policy` the command shows the strategies with their pros and cons and asks.

The file looks like this:

```yaml
# Created by `maruvan project new` on 2026-12-03 from https://example.org/.
# Check the title and description before the first run.
maruvan: '1.0'
kind: project
name: example-org
title: Example Domain
description: 'Website: https://example.org/. Draft description, please refine.'
target:
  url: https://example.org/
  type: website
  scope: site
strategy:
  id: web.site.http
```

Edit the title and the description: they go into the archive package. Strategy options go
under `strategy.options`, for example a smaller page limit for a first try:

```yaml
strategy:
  id: web.site.http
  options:
    max_pages: 200
```

The same can be set when drafting: `--set max_pages=200`. Check the file:

```bash
maruvan project validate project.yaml
```

All fields: [Project file](../reference/project-file.md). All options of every strategy:
[Strategy reference](../reference/strategies.md).

## 3. Look at the plan

```bash
maruvan run project.yaml --dry-run
```

A dry run downloads nothing. It prints the plan as JSON: the strategy, the options in
effect, the limits and an estimate of the size where the strategy can make one.

## 4. Run the capture

```bash
maruvan run project.yaml
```

The first capture asks where to keep the storage, the folder of all projects and captures
(since 0.2). Press Enter for the usual folder.

Progress goes to the terminal as the crawl runs (shortened; the storage path is the Linux
default, see [storage and environment](../reference/storage-and-environment.md)):

```text
project example-org: ~/.local/share/maruvan/storage/collections/default/projects/example-org
capture cap_01M8XD0VM8EYA7FJSX008WZ8Q4: …/captures/20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4.partial
strategy web.site.http 0.1.0: https://example.org/
crawling https://example.org/ (scope host, robots pages; limits: 200 pages, 5.0 GB, 12h)
[1s] crawl: 1 pages, 777 B — https://example.org/
complete: 2 pages, 3 page resources, 857 B in 2s
saved: …/captures/20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4
```

Add `-v` to see every saved URL, `--debug` for HTTP requests, `-q` for errors only.

If the run stops — Ctrl+C, a closed laptop, a killed process — run the same command again
and it continues where it stopped. `--fresh` starts over instead. More in
[Interrupted and large captures](../guides/large-captures.md).

## 5. Check and export

List the captures of the project:

```bash
maruvan captures list example-org
```

```text
cap_01M8XD0VM8EYA7FJSX008WZ8Q4  complete    2026-12-03T07:31:08Z web.site.http    0.0 MB
```

Show a summary of it (add `--json` for the full provenance manifest):

```bash
maruvan captures show example-org
```

Export the latest capture as WACZ:

```bash
maruvan export example-org --format wacz -o example-org.wacz
```

Open the WACZ file in [ReplayWeb.page](https://replayweb.page/) to browse the saved site. With
the [`view` extra](installation.md#optional-replaying-saved-websites) (since 0.3) you can look
at the capture without an export:

```bash
maruvan view example-org
```

## What you have now

The capture is a folder in the storage: a BagIt package that makes sense without Maruvan.

```text
20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4/
├── bagit.txt, bag-info.txt         BagIt declaration, status and description
├── manifest-sha256.txt             checksums of every data file
├── tagmanifest-sha256.txt
├── maruvan.json                    provenance: what, when, how
├── project.yaml                    the project file as it was run
├── README.txt                      what this is and how to open it
└── data/
    ├── web/                        WACZ layout: WARC, CDXJ index, pages, datapackage
    └── normalized/entities.jsonl.gz
```

Read more in [The capture package](../concepts/capture-package.md).

## Next steps

- Do the same in a browser window: [The interface in the browser](../guides/interface.md).
- Save other kinds of resources: [Guides](../guides/README.md).
- Learn how detection, strategies and projects fit together:
  [How Maruvan works](../concepts/how-it-works.md).
- Run Maruvan from cron, CI or an AI agent:
  [Automation and AI agents](../guides/automation-and-agents.md).
