### Fixed

- **A source that answers HTTP 4xx in the middle no longer deletes what is saved** (FR-JOB-06, FR-JOB-07). The
  same command goes on with the interrupted capture:
  - `wiki.*`: the pages that were found stay when the wiki refuses one of its lists. The next run also asks
    again for the pages that the wiki refused in that run.
  - `file.http`: the received part stays when the server refuses the rest of the file.
- **An interrupted capture stays when it cannot be resumed**, for example because the source is gone (HTTP 404). It
  may be the only copy, and one more run deleted it. `--fresh` starts a new capture.
