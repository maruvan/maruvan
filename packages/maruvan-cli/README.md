# maruvan

Command line tool of Maruvan. Early development: `version`, `describe`, `detect`,
`project new`, `project validate` and `run` (strategy `file.http` only) work so far.

```bash
uv tool install maruvan
maruvan describe --json
maruvan detect https://example.org/report.pdf
maruvan project new https://example.org/report.pdf -o report.yaml
maruvan project validate project.yaml
maruvan run project.yaml --dry-run
maruvan run project.yaml
```
