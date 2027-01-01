---
paths:
  - "packages/maruvan-strategies/src/maruvan_strategies/video/*.py"
  - "tests/video_fixture.py"
  - "tests/test_video_ytdlp.py"
  - "tests/test_video_detect.py"
  - "tests/test_incremental_video.py"
---

# Videos (`video.ytdlp`)

ADR-0062. yt-dlp is a separate program, never a library: the user updates it without Maruvan. How it is
installed in its newest version (`rolling`) is in `plugins-and-tools.md`.

## The parts

- `addresses.py`: what an address of a known video site names, and its canonical form. Only hosts that the
  address alone tells; a page of `vk.com` that is no video is left to the other detectors. A canonical address has to give
  itself again (`tests/test_video_detect.py`).
- `ytdlp.py`: the two kinds of runs (`look`, `download`), what is always off (FR-AGT-07), and `reason_of`, which makes a word
  of the text after `ERROR:`. yt-dlp exits with 1 for every failure, so its words are all there is. The order of
  `REASONS` matters: YouTube says "unavailable" of a video that is closed in a country, too.
- `info.py`: the documents of yt-dlp. `cleaned` takes out cookies, headers and signed addresses; **nothing that came from
  yt-dlp goes into a package without it**. `lists_of` merges the tabs of a channel: YouTube gives the
  channel its handle as `id` and the tabs `channel_id`, which is the key of the merged list.
- `state.py`, `strategy.py`: the queue in `.tmp/videos.sqlite`. The first item is the address of the project (`depth` 0),
  whatever it is; a list replaces its item with its entries.
- `entities.py`, `normalize.py`: the entities from `raw/yt-dlp/`, by both the run and the normalizer.
- `unchanged.py`: incremental captures.

## Secrets

The document before it is cleaned, the cookie file and the cache of yt-dlp are only in `Private`, a folder with mode 0700
outside the capture. yt-dlp writes into the cookie file that it reads, so it never gets one of the user. `cookie_lines` makes a
cookie of `.example.org` one of the named host (FR-AUTH-11). The standard output of `look` goes to a file
(`Tool.run(output=…)`), not to the log.

`environment` sends yt-dlp the way of Maruvan's own requests: with `HTTP_PROXY` alone it would use it for https too.

No option of a project becomes an argument of yt-dlp as it is: `--exec` would run any command.

## The real yt-dlp

The fake of `tests/video_fixture.py` copies what the real one was seen to do; keep it so when you change it.

- `--load-info-json` begins again at `webpage_url` after a failure: the document for `download` has none (`PAGES`).
- Without `--ignore-errors` a subtitle that is not there ends the whole video.
- Until the end of a run all files are `media.*`, the cover too; they get `thumb.*` and `sub.*` in the last step. After an
  interruption they are still `media.*` (`_downloaded`).
- A list that breaks off gives a document with `entries: [null]` and an error: `look` takes it for no answer.
- A channel with one tab has `channel_id` as `id`; with more tabs (`videos`, `streams`, `shorts`, never `playlists`) the handle
  (`VideoSite.tabs`). Entries have titles and durations (Shorts no durations) and no dates.
- YouTube asked whether it is a robot after 27 videos in five minutes, with the default pause and their comments.
- Dailymotion gives at most 1000 entries of a list and says nothing about more (`cut_short`), without titles and durations.
- yt-dlp warns that `curl_cffi` is not there. That stays so: to pass for a browser is going around a protection (ADR-0062).
- Its errors give advice about its own options (`--cookies`, a VPN, `yt-dlp -U`): `Answer.said` leaves it out.

Try a change with the real one on a local page with `<video>`, without a request to a video site: install it into another
`MARUVAN_TOOLS_DIR`, which needs the user's yes.

## What does not come

- `NOT_GIVEN`: the site does not give it to this user; `skipped`, the capture stays complete.
- A file that is not there (404) while its page is: `failed:no_file`, never `gone`, which the history shows as deleted.
- Any other failure is `failed`, and the capture partial. So are subtitles and covers that did not come (`missing`).
- `bot_check` and `rate_limited` raise `Blocked` and leave the item in the queue.
- Five of `ODD` in a row end the run. They stay `failed`, so the same command goes on after them, and it asks
  for them again when yt-dlp has another version (`queue_again`). Otherwise a channel that begins with five broken videos could
  never be saved.
- The failures of the address of the project (`depth` 0) are errors of the run (`refused`).

## Dates

A list of YouTube has no dates: every video is asked for, and after `MAX_OLD` older ones in a row the rest of that **tab** is
skipped (`part`): each tab has its own order. Playlists have no order, so nothing is skipped there. With dates a video of YouTube is first asked
for without its comments, which may take 50 requests, and once more with them when its day is right (`_dates_first`).

## The history

The area is the first list with kinds `playlist` and `video`, when it was read to its end (`Answer.whole`: no error and no
warning about a cut list). A failed entry that may be a list is a branch that was not read, and so is an empty list: an old
yt-dlp may give one of a channel that has videos, without an error. Files and comments are in no area.

An incremental capture leaves a video alone when its title in the list is the saved one and all its files are there: lines
`same` for the video, its files and its comments. Of a video that it asks for, the picture is kept when its height is the same.
