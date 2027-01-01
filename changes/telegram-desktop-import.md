### Added

- **Chats that Telegram Desktop exported** (`import.telegram_desktop`, ADR-0060). `maruvan import ChatExport_2026-12-30` makes a
  project with a capture of a chat, group or channel from an export in the format JSON, also of one that is closed
  today. Of the export of a whole account you choose the chats with `--chat` or take all with `--all-chats`; contacts,
  sessions and other data of the account are not imported. `result.json` of the chat stays as it is, and the messages are found
  by `maruvan search` and shown as those of a channel that Maruvan saved itself. A ZIP file with the folder is
  imported without unpacking it. The command says which files the export
  left out. Exports of old versions of Telegram Desktop are read too. See
  [the guide](docs/guides/local-imports.md#telegram-importtelegram_desktop).

### Changed

- The results of the MCP server are JSON without spaces between the parts, which is about a tenth less to read for an agent.
