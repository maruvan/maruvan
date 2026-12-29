# Changes that are not released yet

One file for each change, so that two pull requests never edit the same lines. A release puts
them into [`CHANGELOG.md`](../CHANGELOG.md) and deletes them.

Add a file with a name that says what changed, such as `changes/section-scope.md`, with the
headings of the changelog that you need: `Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`,
`Security`.

```markdown
### Fixed

- **A crawl of one part of a site takes its pages from all sitemaps** (`web.site.http`, FR-CRW-21).
  What was wrong, what happens now, and what the user has to do.
```

- Write for the user of Maruvan: a change that nobody notices outside the code needs no file.
- Lines go into `CHANGELOG.md` as they are, so a link is written from the root of the repository:
  `[cli](docs/reference/cli.md)`.
- A change of something that is not released yet edits the file of that change, or the entry
  under `Unreleased` in `CHANGELOG.md` if it is there. A bug that no release had is not `Fixed`.
- Do not add entries to `CHANGELOG.md` itself.

See what the next release would say:

```bash
uv run python scripts/changelog.py
```

Check the files, as `tests/test_changelog.py` does:

```bash
uv run python scripts/changelog.py --check
```
