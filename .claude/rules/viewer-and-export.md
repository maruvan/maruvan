---
paths:
  - "packages/maruvan-core/src/maruvan_core/viewer/*"
  - "packages/maruvan-core/src/maruvan_core/view.py"
  - "packages/maruvan-core/src/maruvan_core/view_texts.py"
  - "packages/maruvan-core/src/maruvan_core/export.py"
  - "packages/maruvan-core/src/maruvan_core/wacz.py"
  - "packages/maruvan-core/src/maruvan_core/sessionids.py"
  - "packages/maruvan-replay/**/*"
  - "scripts/vendor_replay.py"
  - "tests/test_view.py"
  - "tests/test_replay.py"
  - "tests/test_export*.py"
---

# Export and `maruvan view`

## Export

Export (`export.py`): WACZ, BagIt ZIP, entities as JSONL and CSV (`CSV_COLUMNS`), and the static
HTML view in `view.py` (FR-EXP-05): pages from the entities through a temporary SQLite file, media
copied under `data/` with package paths, no scripts and a CSP against requests.
`personal_data_warnings` (FR-EXP-08) is shown before every export and in the view.

## The viewer

View (`viewer/`, FR-EXP-11, ADR-0038): `maruvan view` starts two servers of the standard library on
127.0.0.1 (`server.py`: `Host`, `Origin`, a secret in the path, ranges, one CSP on every answer).
`ReplayServer` is the origin of the saved content: `wacz.py` gives `data/web` as a WACZ made on the
fly (`VirtualWacz`; a large index in blocks and extra pages in a temporary folder), and `worker.js`
loads the unmodified wabac.js and adds the CSP to what it answers, because saved pages share its
origin.

What wabac.js does not find, and a page it takes for a query that is not saved (it takes the query
most alike), it asks for at `replay/saved`: `saved_address` of `wacz.py` looks in the index for the
URL, also under the other scheme, with or without `www.`, and without tracking and session
parameters (`sessionids.py`), and says whether the other page is the same one; if not, the reader
gets "Archived Page Not Found".

wabac.js reads the addresses of links as UTF-8: the `TextDecoder` that `worker.js` gives it while it
loads keeps the bytes of those in another encoding, such as windows-1251.

Of an index in blocks wabac.js reads the right one at once only for a page or an `<iframe>`, else
seven at a time from the first of the path, so it takes another query although the right one is
saved: `worker.js` gives a `<frame>` out for an `<iframe>` and asks again for the rest
(`askAsPage`).

`frames.js` is a part of every saved page (`injectScripts` of the player): it follows a link that
names another frame from inside that frame, because `sandbox` lets a page change only itself, and so
it does with `window.open` of a script after a click; it shows the place that the address of a page
of frames names (`#place`), and follows the link itself when a script asks the site for that place
with a query.

Other captures go through `LiveView` of `view.py`, page by page, in the language of the user
(`view_texts.py`) and in local time; an exported view is English and UTC. `ShellServer` is the page
around it (`shell.js`, `shell.css`, `texts.py` in ru and en) and never gets saved HTML.
`tests/test_view.py` attacks it in a real browser (AC-21), `tests/test_replay.py` replays a saved
site of 500 pages with the site switched off (AC-03).

## The player

`packages/maruvan-replay/` — ReplayWeb.page under AGPL-3.0-or-later (ADR-0038): unmodified files,
`replaywebpage.json` with versions, sources and checksums, no Python code. Never edit or import it;
`scripts/vendor_replay.py` takes a newer release. The extra `maruvan[view]` installs it.
