### Fixed

- **A source that answers HTTP 4xx in the middle no longer deletes what is saved** (FR-JOB-06, FR-JOB-07). The
  same command goes on with the interrupted capture:
  - `wiki.*`: the pages that were found stay when the wiki begins to refuse everything. The next run also asks
    again for the pages that the wiki refused in that run.
  - `file.http`: the received part stays when the server refuses the rest of the file.
- **An interrupted capture stays when it cannot be resumed**, for example because the source is gone (HTTP 404). It
  may be the only copy, and one more run deleted it. `--fresh` starts a new capture.
- **`wiki.*`: a list that the wiki keeps closed no longer ends every run** (FR-JOB-07), such as the pages of one
  namespace or space, the files or the log of MediaWiki. The capture has the rest of the wiki and ends as `partial`
  with exit code 3; `coverage.failed_lists` names the list and the reason.
