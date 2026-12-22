# How Maruvan works

[Русская версия](../ru/concepts/how-it-works.md)

Maruvan archives *resources*, not URLs. A link can point to a website, a single page, a
file, a Telegram channel, a wiki or a public folder of a file storage. Each kind of
resource has its own best way to be saved. Maruvan finds out what is behind the link and
offers the ways that fit. Each way is called a *strategy*.

This page explains the model behind the commands. For the commands themselves see the
[quickstart](../getting-started/quickstart.md) and the [CLI reference](../reference/cli.md).

## From a link to an archive

```mermaid
flowchart LR
    L[Link] --> D[Detection]
    D --> C[Candidates<br/>and strategies]
    C --> P[Project<br/>project.yaml]
    P --> R[Run]
    R --> K[Capture package]
    K --> E[Export]
    P -. next run .-> R
```

1. **Detection** (`maruvan detect`) recognizes what is behind a link.
2. **Assessment** rates the installed strategies for each recognized resource and marks one
   as recommended.
3. **Project** (`maruvan project new`) records the choice in a `project.yaml` file: what to
   save, with which strategy and options, over which network settings.
4. **Run** (`maruvan run`) executes the project and writes a new *capture*.
5. **Capture package** is the result: a self-contained BagIt bag with the source data,
   checksums and a provenance manifest.
6. **Export** (`maruvan export`) turns a capture into a file to hand over: WACZ, a BagIt
   ZIP, JSON Lines, CSV or a static HTML view.

## Detection

Detection takes a link, a bare domain such as `example.org` or a Telegram handle such as
`@channel`. It normalizes the input first: it adds `https://`, lowercases the host,
converts international domain names and drops tracking parameters (`utm_*`, `fbclid`,
`gclid` and the like). Links with a user name or password are refused.

*Detectors* then look at the link. Each detector is a plugin from the `maruvan.detectors`
entry point group. A detector works in two steps:

- `match_url` checks the address without the network and says whether the link is worth
  probing.
- `probe` makes a few light requests: headers, meta tags, service addresses such as
  `/wp-json/` or `api.php`.

All detectors of one detection share a request budget: at most 20 requests and 15 seconds.
Responses are cached, so two detectors that need the same page cost one request.
Detection is as polite as a capture: requests to one host keep its rate, and a host that
asks to wait with `Retry-After` is not asked again before that time. A project detected at
its first run goes through its own proxy, with its own User-Agent and other `network`
settings.
Specific detectors (files, WordPress, wikis, FTP, S3, Nextcloud, Telegram, Yandex Disk,
Google Drive) run first. The generic website and page detector only adds candidates as a
fallback, and not at all when the link clearly belongs to a platform such as `t.me`.
A link that redirects is matched again at the address it leads to, so a short link to
`t.me` is detected as a Telegram channel. The same candidate found by several detectors
is one candidate with the evidence of all of them.

The result is a list of *candidates*. Each candidate has:

- `resource_type`, such as `website`, `website.mediawiki`, `telegram.channel`, `file`,
  `storage.s3` or `cloud.nextcloud`;
- `scope`, such as `site`, `page`, `channel`, `post`, `folder` or `file`;
- `canonical_url`, a `title` when one was found and a `confidence` from 0 to 1;
- evidence, access level and a size estimate when the source tells it.

The full document follows the `detection` JSON Schema; `maruvan detect --json` prints it.

## Strategies and the recommendation

A strategy declares the resource types it can save. A strategy for `website` also applies
to more specific types such as `website.wordpress`. For each candidate, Maruvan asks every
matching strategy to *assess* it: is it applicable, how well does it fit, what are the pros
and cons, how many requests and how much time will it take.

The recommendation is the strategy with the best score. The score comes from four criteria,
each rated from 0 to 1 (`rating` in the JSON):

| Criterion | Weight | Meaning |
|---|---|---|
| `completeness` | 35% | How much of the resource the strategy saves |
| `access` | 30% | What it needs from you first: nothing (1), a program or a browser to install (0.5), an account or a key (0.2). 0: the source is closed to it |
| `reliability` | 20% | How sure the result is: a documented interface, checked files |
| `speed` | 15% | How few requests it makes |

So a public Telegram channel is recommended without an account, although an account would
save more, and a page is recommended for the browser only when the browser support is
installed. Your choice always wins: `--strategy` takes any strategy that applies.

The number of requests (`estimate.requests`) is counted from what detection already knows,
such as the number of posts, without asking the source for more. The time
(`estimate.duration_s`) is rough: these requests at the per-host rate, and the known bytes at
5 MB/s. What is unknown is left out; the dry run of a project counts more exactly.

Maruvan never switches strategies silently. When several strategies apply and the user did
not choose one, `maruvan project new` in a terminal shows them as a choice card and asks.
Without a terminal, and in `maruvan run`, the command stops with exit code 2 (`usage`) and
lists the options. Pass `--strategy ID` to choose, or `--policy recommended` to accept the
recommendation. When a resource is recognized but no installed strategy can save it
(for example a Telegram user account today), Maruvan says so instead of falling back
to something else.

All strategies and their options: [strategy reference](../reference/strategies.md). Which
one to pick for which source: [guides](../guides/README.md).

## Projects

Every export of data is a *project*. A project is a YAML file, usually named
`project.yaml`. It holds:

- a machine name, a title and a description;
- the `target`: a `url`, or a local `path` for import strategies (format 1.1);
- the `strategy` with its options;
- `network` settings: `robots.txt` policy, rate limits, proxy, timeouts and more;
- `credentials`: references by name such as `browser_profile:work`, never secrets.

The project file is the source of truth. It can live anywhere, for example in a git
repository of an archiving campaign. `${VAR}` and `${VAR:-default}` in string values are
taken from the environment at run time. A project is validated against the project schema
and against the options schema of its strategy; errors point to the line and the field.

The fields: [project file reference](../reference/project-file.md).

## Runs and captures

`maruvan run project.yaml` executes a project. The first run *registers* the project in the
storage: it copies the file into the project folder and assigns a permanent id (`prj_…`).
Later runs update the stored copy. If the stored copy was changed since the last run, the
run stops with exit code 6 (`conflict`) until you pass `--force`.

Only one run of a project works at a time: a lock file in the project folder makes a second
run stop with exit code 6.

Each run writes a new *capture* (`cap_…`). Captures are never overwritten: saving the
resource again creates another capture next to the first one. A capture starts as a
`.partial` folder and becomes final with an atomic rename at the end. If a run with a
*resumable* strategy is interrupted or blocked by the source, the next `maruvan run` of the
same project continues the same capture. See [interrupted and large captures](../guides/large-captures.md).

## Storage

The storage is a folder with all registered projects and their captures:

```
<storage>/
└── collections/
    └── <collection>/                  default: "default"
        └── projects/
            └── <project name>/
                ├── project.yaml       stored copy, with the project id
                └── captures/
                    └── <YYYYMMDDTHHMMSSZ>-<capture id>/
```

The `collection` field of a project groups projects; without it the project goes to the
`default` collection. The default storage location, `--storage` and `MARUVAN_STORAGE`:
[storage and environment](../reference/storage-and-environment.md).

`maruvan run --no-register --output DIR` writes a capture to a folder of your choice and
leaves the storage alone.

## Two layers of data

A capture keeps data in two layers:

- **The source layer** is what came from the source: WARC records of HTTP exchanges,
  downloaded files, API responses, mail messages as they were. It is never changed.
- **The normalized layer** is a list of *entities*: pages, files, messages, folders,
  wiki pages and so on, in `data/normalized/entities.jsonl.gz`. Each entity points back to
  its source record through `raw_ref`. Entities serve viewing and search.

Entities can be built again from the source layer, without a request to the source
(development version of 0.2). When a new version of Maruvan reads pages or messages better,
[`maruvan normalize`](../reference/cli.md#maruvan-normalize) brings this to the captures you
already have. The package does not change: the new entities are kept beside it in the
storage, and search and the exports use them.

What exactly goes where: [the capture package](capture-package.md).

## Export

A capture is already a valid BagIt bag. `maruvan export` packs it for handing over:

- `wacz` — the web part of a capture as a WACZ file for replay tools;
- `bagit` — the whole capture as a ZIP;
- `jsonl` — the normalized entities as plain JSON Lines;
- `csv` — the entities as a table, one row per entity;
- `html` — a static HTML view that opens in any browser without Maruvan.

See [export](../guides/export.md).

## What is not built yet

The design goes further than the current version. Scheduled and incremental captures,
comparison of captures, full-text search, viewers and the graphical interface are
**Planned (0.2 and 0.3)**; see the [roadmap](../roadmap.md). The top-level `limits`,
`schedule`, `export` and `llm` sections of the project file are accepted by the schema but
not used yet; limits of a capture are set in the strategy options.

Background, in Russian: [concept, section 5](../01-concept.md) and the
[technical specification](../02-technical-specification.md).
