### Added

- **Mirrors of websites that HTTrack and wget made** (`import.mirror`, ADR-0065). `maruvan import ~/mirrors/example.org` makes a project
  with a capture of a website that was saved as a folder with files, and a folder with several mirrors of HTTrack gives a project for
  each. Every file gets its original address, from the cache of HTTrack where there is one, and its checksum; the pages and
  documents are found by `maruvan search`. The command says what HTTrack could not save. Its cookies and logs are not copied. See
  [the guide](docs/guides/local-imports.md#mirrors-of-httrack-and-wget-importmirror).
