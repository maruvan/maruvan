### Fixed

- `maruvan notifications list --json` and the page Monitoring could give a number of unread notifications that did
  not fit the list beside it, such as 1 with an empty list, when a run ended at that moment (FR-SCH-04). The list
  and the number are read at one moment now.
