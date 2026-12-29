### Fixed

- **An interrupted capture no longer goes on with another login** (FR-JOB-06). When `credentials` of the project were
  changed before the capture was resumed, one capture got what two accounts see and named only the second. Without
  any credentials it even lost the warning about personal data before an export. Now the run stops with exit code 6,
  before it asks the source for anything, and the interrupted capture stays as it is: put the old credentials back into the
  project to continue it, or use `--fresh` to start a new one. A login that ended is no change: log in again under the same
  label and run the same command. A capture that an earlier version began does not say what its credentials were
  and is resumed as before.
- `continue_partial` of `web.site.http` no longer takes the saved pages of a capture that was made with other
  credentials (FR-JOB-08): a new capture starts, and the log says why.
