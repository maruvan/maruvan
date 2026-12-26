# maruvan-schemas

JSON Schemas (draft 2020-12) of Maruvan formats. They are the contracts between the core,
the CLI, the MCP server, plugins and external tools, and they are published so that
other programs can validate Maruvan files.

| Name | File | Describes |
|---|---|---|
| `project` | `project-1.0.schema.json` | Project file `project.yaml` (spec section 5.5, appendix E) |
| `manifest` | `manifest-1.0.schema.json` | Capture manifest `maruvan.json` (appendix C) |
| `entity` | `entity-1.0.schema.json` | Normalized entity (section 5.3, appendix D) |
| `detection` | `detection-1.0.schema.json` | Detection result with candidates and strategy assessments (appendix A) |
| `checked` | `checked-1.0.schema.json` | Line of `data/normalized/checked.jsonl.gz`: an object that a capture checked and did not save (FR-VER-04) |
| `annotations` | `annotations-1.0.schema.json` | File of `maruvan annotations export` (FR-STO-15) |
| `event` | `event-1.0.schema.json` | Progress and job events: CLI `--progress json`, SSE, MCP |
| `describe` | `describe-1.0.schema.json` | Output of `maruvan describe --json` (FR-AGT-01) |
| `extra/<strategy id>` | `extra/<strategy id>-1.0.schema.json` | `extra` of the entities of a built-in strategy, one definition per kind in `$defs` (FR-ENT-09) |

Schema files live in `src/maruvan_schemas/json/`. A breaking change gets a new major
version and a new file; a minor version only adds optional fields.

```python
import maruvan_schemas

schema = maruvan_schemas.load("project")
# the schema an artifact of a capture names in maruvan.json
extra = maruvan_schemas.by_id("urn:maruvan:schema:extra:telegram.channel.preview:1.0")
entity_extra = extra["$defs"]["message"]
```
