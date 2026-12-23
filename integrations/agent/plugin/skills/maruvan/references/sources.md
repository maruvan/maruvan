# Saving the sources of a text

The user, or you yourself, wrote something that refers to pages on the web: a report, an
article, a set of notes, an answer with links. Pages change and disappear. This scenario saves
every address once, in one collection, and gives each a capture and a citation line.

Use it when the user asks to save the sources, the links or the references of a text. Offer
it, in one sentence, when you hand over a text with web sources and the user has asked for
something that must stay checkable. Never start it unasked.

## 1. Write the list

Take the addresses the text really refers to, not everything you opened on the way. Write them
into a new folder as a CSV file, with the title each source has in the text:

```csv
url,title
https://example.org/report-2026,Annual report 2026
https://example.org/data.pdf,Data appendix
```

- Leave out addresses that only work for the user: a private document, a link with a token or
  a signature in it. Name them to the user as not saved.
- Do not correct or replace an address, and do not add pages the text does not mention.
- Show the user the list, or its length when it is long.

## 2. Create the projects

```bash
maruvan project new --from-file DIR/sources.csv -o DIR/projects --scope page --collection NAME --json
```

`--scope page` is what keeps a source a source: only the page, file or post at the address
is saved. Without it, a link to a home page becomes a crawl of the whole site and a link to one
post becomes the whole channel. `--collection` is a short name of the text in lowercase Latin
letters, digits and hyphens.

Read the result:

- `created`: `input` is the address of the list, `name` the project made for it.
- `ambiguous`: pages that can be saved in several ways. Ask once for the whole list, not
  page by page: tell what the ways are and which one is recommended. When the user agrees to
  the recommended one, run the same command with `--policy recommended --force`; for another
  choice create those projects one by one with `--strategy` and `--scope page`.
- `failed`: say why. With `exit_code` 8 the page is gone or does not answer; that is worth
  knowing in a text that cites it. A link to a whole channel or folder is refused: ask whether
  all of it is wanted, and save it as an ordinary project if so.

## 3. Estimate, ask, run

As for any folder of projects: validate it, make a dry run, show the list with the summed
estimate, get one yes, run it in the background.

```bash
maruvan project validate DIR/projects --json
maruvan run DIR/projects --dry-run --json
maruvan run DIR/projects --yes --json --progress json > DIR/run-result.json 2> DIR/run-events.jsonl
```

## 4. Give each source its capture and its citation

```bash
maruvan cite --collection NAME --json
```

`citations` has the latest capture of every project of the collection: `project`, `url`,
`path`, `capture_id`, `status` and the citation line in `text` (also `bibtex` and `csl`).
Match `project` with `name` of `created` to find the address of the text. `missing` lists the
projects without a finished capture, and the exit code is then 3.

Report a table, one row per address of the list, none left out:

- the address and the title;
- the capture: `capture_id` and `path`, and that `maruvan view CAPTURE_ID` opens it;
- the citation line, exactly as given: the checksum in it is what makes it checkable;
- for a `partial` capture, what is missing; for an address that was not saved, why.

Say that the captures show the pages as they were on the day of the capture, which may differ
from the day the text was written. A page behind a login or a paywall is saved as Maruvan saw
it. Put the citations into the user's text only when they ask for it.

## Later

The collection stays. For sources added later, write a new list into a new folder and use the
same `--collection`; `maruvan cite --collection NAME` then gives all of them. To save the same
pages again, run the folder again: each project gets a new capture and the old ones stay.
