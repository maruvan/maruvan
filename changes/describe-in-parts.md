### Changed

- **The MCP tool `describe` gives the whole document in parts** (`maruvan mcp`, FR-AGT-24): with `full=true` a result has as
  many strategies as fit and `next_cursor`. Call the tool again with `cursor` set to it until it is `null`. The CLI
  `maruvan describe --json` still prints everything at once. See [the tools](docs/reference/mcp.md#tools).
