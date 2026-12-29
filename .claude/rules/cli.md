---
paths:
  - "packages/maruvan-cli/src/maruvan_cli/app.py"
  - "packages/maruvan-cli/src/maruvan_cli/console.py"
  - "packages/maruvan-cli/src/maruvan_cli/choice.py"
  - "tests/test_cli*.py"
  - "tests/test_output_masking.py"
---

# The CLI

## Output and questions

Human output goes to stderr through `console.py` (events, progress line, logging); results go to
stdout.

`choice.py` is the strategy choice card of `project new` in a terminal (FR-CLI-12); without a TTY or
with `--json` nothing asks.
