### Added

- **What takes the space on the disk** (`maruvan serve` and `maruvan storage usage`, FR-STO-10, ADR-0070). A page in the library, and
  a command, show how much the storage takes by part (captures, trash, search index, catalog), by kind of data, by collection and by
  project, with what interrupted captures hold. A file that several captures share counts once, so the number of the trash is
  what emptying it gives back. See [the guide](docs/guides/interface.md#see-what-takes-the-space).
