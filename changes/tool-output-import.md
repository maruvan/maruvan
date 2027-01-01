### Added

- **The output of wparc and ydiskarc** (`import.wparc`, `import.ydiskarc`, ADR-0061). `maruvan import blog.example.org` makes a
  project with a capture of a folder that wparc or ydiskarc wrote without Maruvan, also when the site or the folder of Yandex Disk
  is gone; a folder with several of them gives a project for each. The captures are viewed and searched as those that Maruvan
  made with these tools itself. Both tools are quiet about what they did not save, so the import compares the files with the lists and
  with the checksums of Yandex Disk, and says what is missing or damaged. See
  [the guide](docs/guides/local-imports.md#output-of-wparc-and-ydiskarc-importwparc-importydiskarc).
