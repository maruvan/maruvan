# Documentation

[Русская версия](../ru/development/documentation.md)

This page explains how the Maruvan documentation is organized, how to keep it accurate,
and how it is meant to grow. Read it before you add or change a page.

## Audiences

The documentation serves four groups of readers:

- **Users** who save resources with the `maruvan` command.
- **Integrators** who drive Maruvan from scripts, CI or AI agents and rely on its JSON
  output, events and exit codes.
- **Contributors** who change Maruvan itself.
- **Plugin authors** who write strategies and detectors in their own packages.

## Kinds of pages

Pages are split by what the reader needs at the moment, in the spirit of
[Diátaxis](https://diataxis.fr/). Each kind has its own folder in `docs/`.

| Kind | Folder | Answers | Rules |
|---|---|---|---|
| Tutorial | `getting-started/` | "How do I start?" | One path from nothing to a result. Every step works as written. No choices, no digressions |
| How-to guide | `guides/` | "How do I save X?", "How do I do Y?" | Task first. Show a working project file and commands. Mention only the options that matter and link to the reference for the rest |
| Explanation | `concepts/` | "Why does it work this way?" | The model and the reasons. No step-by-step instructions, no option tables |
| Reference | `reference/` | "What exactly does this option do?" | Complete and exact. Structured like the thing it describes. No advice |

Contributor pages live in `development/`; they mix explanation and how-to for people who
change the code. The [roadmap](../roadmap.md) is the one page about the future.

When a page starts to do two jobs, split it. A guide that grows an option table should
link to the reference instead. A concept page that grows steps should move them into a
guide.

## Language

- `README.md` and all pages in `docs/` outside the design documents are in **English**.
- The design documents are in **Russian**: the concept (`01-concept.md`), the technical
  specification (`02-technical-specification.md`), the strategy catalog
  (`03-strategies.md`), the ADRs (`adr/`), the specifications of Ruarxive tools (`tools/`)
  and research notes (`research/`).
- Code, comments, identifiers and commit messages are in English.

User pages may link to the design documents for background; mark such links
"in Russian".

Every page in `docs/` outside the design documents has a Russian translation under
`docs/ru/`, at the same path as the English page: `docs/ru/guides/ai-agents.md` translates
`docs/guides/ai-agents.md`. The Russian home is [`docs/ru/README.md`](../ru/README.md);
`README.ru.md` translates the `README.md` of the repository the same way.
The English page is the source and links to its translation under its H1. A translation
says so under its H1 and links to its source; its other links lead to translations, and to
an English page only when the link text says so. Translations do not mark links to the
design documents. Anchors of translated pages follow their Russian headings. Change both
pages in the same change; when you cannot translate a change, mark the outdated part of
the translation. The Russian strategy reference is generated together with the English
one (see [generated pages](#generated-pages)).

## Generated pages

Some pages are built from the code, so they cannot drift from it.

| Page | Generator | Source |
|---|---|---|
| [`reference/strategies.md`](../reference/strategies.md) and its translation [`ru/reference/strategies.md`](../ru/reference/strategies.md) | `scripts/gen_strategy_reference.py` | `maruvan describe --json`: strategy classes and their options models; the translation takes the `ru` titles and descriptions of the strategies, the descriptions of options stay in English |
| [`THIRD_PARTY_LICENSES`](../../packages/maruvan-cli/THIRD_PARTY_LICENSES) of the `maruvan` package | `scripts/check_licenses.py --write` | metadata of the installed runtime dependencies, and `licenses.txt` of the built pages |

Never edit a generated page by hand. Change the code (for example the `description` of an
option in the strategy's pydantic model) and run the generator:

```bash
uv run python scripts/gen_strategy_reference.py
```

`tests/test_docs.py` fails when the generated page is out of date.

## Conventions

- **One H1 per page**, at the top. Headings in sentence case: "Interrupted and large
  captures", not "Interrupted And Large Captures".
- **Plain and direct.** Short sentences, active voice, the imperative for instructions.
  Say what the tool does, not what it "allows" or "enables".
- **Only what exists.** Describe what the current code does; check names and defaults
  against the source, `--help` or `maruvan describe --json`. A feature that is not built
  yet is marked **Planned (0.x)** with the release from the roadmap and a link to
  [roadmap.md](../roadmap.md). Remove the marker when the feature lands.
- **Relative links** between pages (`../reference/cli.md#maruvan-run`), so they work on
  GitHub, in a checkout and in a future static site. Link to headings by their GitHub
  anchors.
- **Link, do not copy.** Option tables live in the reference. Guides show the few options a
  task needs and link to the rest.
- **Commands.** Each shell command in its own fenced block tagged `bash`, without a `$`
  prompt, so it can be copied and run alone. Show the output separately when it helps.
  YAML in blocks tagged `yaml`.
- **Examples** use `example.org`, `example.com` and `example.net` and made-up names. Never
  put a real token, password, cookie or personal data in an example.
- **Requirement IDs and ADRs.** Mention `FR-…` IDs and link ADRs where a reader may want the
  reasoning, for example "cookies are masked with credentials
  ([ADR-0016](../adr/0016-cookie-masking.md))". Do not fill user pages with IDs.
- **Exit codes, events and schemas** are described once, in
  [machine interface](../reference/machine-interface.md). Other pages link there.

## When you change the code

Update the documentation in the same change.

| You change… | Update |
|---|---|
| A strategy: new strategy, new or changed option, new output | Run `scripts/gen_strategy_reference.py`; its `extra` schema in `schemas/src/maruvan_schemas/json/extra/` and its raw formats in `concepts/capture-package.md`; the guide for that kind of source in `guides/`; the list of sources in `README.md`; the [roadmap](../roadmap.md); the catalog section in `03-strategies.md` if the result differs from its design |
| A detector | The guide that covers the resource; [how Maruvan works](../concepts/how-it-works.md) if detection behaves differently |
| A CLI command or option | [`reference/cli.md`](../reference/cli.md); the guides that use it; the quickstart if the first steps change; the agent skill in `integrations/agent/skill/` (`tests/test_agent_skill.py` checks it) |
| An external tool | Its `ToolSpec`; [installation](../getting-started/installation.md) if users must install it; the guide of the strategy that uses it |
| JSON output, events or exit codes | [`reference/machine-interface.md`](../reference/machine-interface.md), the schemas in `schemas/` and their examples in `tests/fixtures/`, [automation and AI agents](../guides/automation-and-agents.md) |
| A field of `project.yaml` | [`reference/project-file.md`](../reference/project-file.md) and the `project` schema; bump the format version if the change is not only an added optional field |
| The capture package layout or the manifest | [the capture package](../concepts/capture-package.md) and the `manifest` schema |
| Defaults of politeness, masking or credentials | [safety and ethics](../concepts/safety-and-ethics.md), [logins and client certificates](../guides/logins-and-certificates.md) |
| Storage folders or environment variables | [`reference/storage-and-environment.md`](../reference/storage-and-environment.md) |
| Installation or dependencies | [installation](../getting-started/installation.md); for a runtime dependency, run `scripts/check_licenses.py --write` (its license must be on the allow-list of [ADR-0001](../adr/0001-license.md)) |
| A screen of the interface | [the interface in the browser](../guides/interface.md), all languages of `ui/src/locales/`, and the build in `ui/` ([architecture](architecture.md#the-pages)) |
| The package structure or the run flow | [architecture](architecture.md); for coding agents the rule of the subject in `.claude/rules/`, and `CLAUDE.md` when a folder or a rule comes or goes |
| Anything that a user notices | A file of its own in [`changes/`](../../changes/README.md), not `CHANGELOG.md` |
| A release | The [changelog](../../CHANGELOG.md) (`scripts/changelog.py --release`), the [roadmap](../roadmap.md) (move items from planned to built), the version line at the top of [`docs/README.md`](../README.md), **Planned** markers that are now done; the steps are in [releasing](releasing.md) |

## Adding a page

1. Decide its kind: tutorial, guide, explanation or reference. Put it in that folder.
2. Name the file in lowercase with hyphens: `guides/video.md`.
3. Start with an H1 and one or two sentences that say what the page is for.
4. Add it to [`docs/README.md`](../README.md) and to the index of its section, such as
   [`guides/README.md`](../guides/README.md) or
   [`reference/README.md`](../reference/README.md).
5. Link to it from the pages that should lead there.
6. Run the documentation checks:

   ```bash
   uv run pytest tests/test_docs.py
   ```

## Checks

`tests/test_docs.py` runs with the rest of the tests:

- the generated strategy reference matches the installed strategies;
- every relative link in `README.md`, `CONTRIBUTING.md`, `CLAUDE.md`, `changes/` and `docs/` points to
  a file that exists, and a link to a heading (`page.md#anchor`) points to a heading that
  exists. Links inside code blocks and inline code are skipped;
- the links of `.claude/rules/`, the rules for coding agents, do too. Every pattern in the `paths`
  of a rule matches a file, a rule has at most 40,000 characters, and `CLAUDE.md` names every rule
  and stays under 200 lines.

Links to external sites are not checked by tests.

## How the documentation can grow

The structure is meant to stay as it is while the product grows. These are ideas for later,
not commitments:

- **More guides** for each new kind of source (video, social networks, CMS through their
  APIs) and for new forms of the product, such as the desktop app (0.7).
- **A static site.** A generator such as MkDocs can read this tree as it is: the folders
  become sections and `README.md` files become their index pages. Relative links keep
  working.
- **Versioned documentation.** Once releases are published, the site can keep one version
  of the docs per release, built from the release tag.
- **More generated reference.** The CLI reference can be generated from the Typer app, and
  the project file reference from the `project` schema, the way the strategy reference is
  generated today.
- **More languages.** Another translation can live under `docs/<lang>/` the way the
  Russian one does (see [Language](#language)), with the English pages as the source.
