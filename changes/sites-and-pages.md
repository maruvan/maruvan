### Changed

- **The home page of a site is recognized as the site**, also when it leads to a page below, such as `/en/` or
  `/wiki/Main_Page` (`maruvan detect`, `project new`, the interface, AC-02, ADR-0067). Before, the first candidate was that one page,
  and `project new --policy recommended` saved only it. The address of a WordPress or a wiki in a folder of its
  site is the site too. To save one page, use `--scope page`. See [the command](docs/reference/cli.md#maruvan-detect).

### Fixed

- **Sites with a broken IPv6 connection are reached over IPv4** (FR-NET-13). In a network that accepts connections over IPv6 and drops
  them, as some VPNs do, such sites as Wikipedia were `unreachable` for detection and captures while a browser opened them.
- **One file shared in a new version of Nextcloud is recognized as a file**, not as a folder, and has its name as the title.
- **A page that checks for bots and answers 200** (Anubis) gives availability `blocked`, not a website with the title of the check
  (FR-DET-08).
- **Detection of a slow site ends in time** (FR-DET-03): what is asked after the first answer stops after 15 seconds, and the first
  answer has the timeouts of a capture, not a minute for each try.
