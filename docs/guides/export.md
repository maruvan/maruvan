# Export

Every capture is already a BagIt bag in open formats: you can copy its folder from the
storage as it is. `maruvan export` packs a capture into one file for sharing, for a web
archive player or for data analysis.

| Format | File | What it holds | For |
|---|---|---|---|
| `bagit` (default) | `.zip` | The whole BagIt bag of the capture, in one top-level folder | Long-term storage, handing over to an archive |
| `wacz` | `.wacz` | The web part, `data/web/`, as WACZ 1.1.1 | Web archive players such as ReplayWeb.page |
| `jsonl` | `.jsonl` | The normalized entities, one JSON object per line | Analysis, search, import into other tools |

## Choose the capture

```bash
maruvan export example-news --format wacz
```

The target is one of:

- a project name: the latest finished capture of the project;
- a capture id such as `cap_01M8XD0VM8EYA7FJSX008WZ8Q4` (see `maruvan captures list`);
- the path of a capture folder.

`--collection` picks the collection when the project name is not unique, `--storage`
points at another storage. Interrupted captures cannot be exported until they finish.

## Choose the file

Without `-o`, the file goes to the current folder as `<project name>-<capture time>.zip`,
`.wacz` or `.jsonl`. With `-o`, it goes where you say:

```bash
maruvan export example-news --format bagit -o exports/example-news.zip
```

The file is written under a temporary name and renamed when complete, so a failed export
leaves no half-written file.

## WACZ

```bash
maruvan export example-news --format wacz -o example-news.wacz
```

WACZ is available for captures with a web part: `web.site.http`, `web.page.browser` and
`telegram.channel.preview`. The web part of the package is already laid out as WACZ
(`archive/`, `indexes/index.cdxj`, `pages/pages.jsonl`, `datapackage.json`), so the export
only zips it; WARC files and indexes are stored uncompressed inside the ZIP, as the format
requires. For other captures the command stops: they have no web part.

To view it, open the file in [ReplayWeb.page](https://replayweb.page): the site opens as it
was, offline, in your browser. A static HTML view inside each package is
**Planned (0.1)**, and a local viewer, `maruvan view`, is **Planned (0.2)**; see the
[roadmap](../roadmap.md).

To check the file, use py-wacz, the reference validator:

```bash
pip install wacz
```

```bash
wacz validate -f example-news.wacz
```

Exports of Maruvan pass this check; the test suite runs it.

## BagIt ZIP

```bash
maruvan export example-news --format bagit -o example-news.zip
```

The ZIP holds the bag with its manifests, `maruvan.json`, `project.yaml`, `README.txt` and
`data/`. Already compressed files (`.warc.gz`, `.gz`, `.zip`) are stored without
recompression. To check the bag after unpacking, use bagit-python:

```bash
unzip example-news.zip
```

```bash
bagit.py --validate 20261203T073108Z-cap_01M8XD0VM8EYA7FJSX008WZ8Q4
```

## JSON Lines

```bash
maruvan export example-news --format jsonl -o example-news.jsonl
```

This is `data/normalized/entities.jsonl.gz` unpacked: one entity per line — pages, files,
folders, messages, media, depending on the strategy. Entities follow the `entity` JSON
Schema; see the [machine interface](../reference/machine-interface.md) and
[the capture package](../concepts/capture-package.md).

## Captures made with credentials

If the project of a capture lists credentials, `maruvan export` warns that the capture may
contain personal data of other people. Check it before you share the file. See
[logins](logins-and-certificates.md).

## For scripts

With `--json`, the command prints the path, the format, the size in bytes and the capture
folder:

```bash
maruvan export example-news --format wacz --json
```

Other export formats from the specification — CSV, a static HTML site, the Ruarxive
profile of BagIt — are not built yet.

## Related

- [The capture package](../concepts/capture-package.md)
- [`maruvan export`](../reference/cli.md#maruvan-export)
- [Automation and AI agents](automation-and-agents.md)
