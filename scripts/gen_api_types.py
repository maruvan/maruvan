"""Write the TypeScript types of the API of `maruvan serve` (ADR-0004, ADR-0040).

    uv run python scripts/gen_api_types.py

The types come from the OpenAPI description that the server makes from its table of routes,
and from the JSON Schema of a detection. `ui/src/api/client.ts` takes the paths and the types
of requests and answers from the result, so a page cannot ask for something the server does
not have. `tests/test_ui.py` fails when the file is out of date.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from maruvan_cli.serve.routes import openapi
from maruvan_schemas import load

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "ui" / "src" / "api" / "schema.ts"
HEADER = """\
// Made by scripts/gen_api_types.py from the API of maruvan serve. Do not edit.
"""
OVERRIDES = {
    ("Detection", "result"): "DetectionResult | null",
    ("BatchLink", "result"): "DetectionResult | null",
}
"""Fields that the server describes as any object, with the type of their own schema."""
PLAIN = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean"}


def render() -> str:
    """The text of the file."""
    document = openapi()
    lines = [HEADER]
    for name, schema in sorted(document["components"]["schemas"].items()):
        lines.append(interface(name, schema))
    detection = load("detection")
    names = {"candidate": "Candidate", "assessment": "Assessment"}
    lines.append(interface("DetectionResult", detection, names))
    lines += [interface(names[key], schema, names) for key, schema in detection["$defs"].items()]
    lines.append(operations(document["paths"]))
    return "\n".join(lines)


def interface(name: str, schema: dict[str, Any], names: dict[str, str] | None = None) -> str:
    required = set(schema.get("required", []))
    lines = [f"export interface {name} {{"]
    for field, about in schema["properties"].items():
        if about.get("description"):
            lines.append(f"  /** {about['description'].replace('*/', '* /')} */")
        optional = "" if field in required else "?"
        kind = OVERRIDES.get((name, field)) or type_of(about, names or {})
        lines.append(f"  {key(field)}{optional}: {kind};")
    return "\n".join([*lines, "}", ""])


def operations(paths: dict[str, Any]) -> str:
    """The table of paths, and what each takes and gives."""
    table = ["export const OPERATIONS = {"]
    types = ["export interface Operations {"]
    for path, methods in paths.items():
        for method, operation in methods.items():
            name = operation["operationId"]
            if name == "events":
                continue  # a stream, read by api/events.ts
            table.append(f'  {name}: ["{method.upper()}", "{path}"],')
            parameters = operation.get("parameters", [])
            answer = next(v for k, v in operation["responses"].items() if k != "default")
            body = operation.get("requestBody")
            content = body["content"] if body else {}
            sent = content.get("application/json")
            fields = {
                "path": group([p for p in parameters if p["in"] == "path"]),
                "query": group([p for p in parameters if p["in"] == "query"]),
                # a file is sent by api/upload.ts
                "body": type_of(sent["schema"]) if sent else "Blob" if content else "",
                "answer": type_of(answer["content"]["application/json"]["schema"]),
            }
            types.append(f"  /** {operation['summary']} */")
            inner = " ".join(f"{k}: {v or 'undefined'};" for k, v in fields.items())
            types.append(f"  {name}: {{ {inner} }};")
    return "\n".join([*table, "} as const;", "", *types, "}", ""])


def group(parameters: list[dict[str, Any]]) -> str:
    if not parameters:
        return ""
    fields = (
        f"{key(p['name'])}{'' if p.get('required') else '?'}: {type_of(p['schema'])}"
        for p in parameters
    )
    return f"{{ {'; '.join(fields)} }}"


def type_of(schema: dict[str, Any], names: dict[str, str] | None = None) -> str:
    """The TypeScript type of a JSON Schema, for what the models of the server use."""
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return (names or {}).get(name, name)
    if "const" in schema:
        return json.dumps(schema["const"])
    if "enum" in schema:
        return " | ".join(json.dumps(value) for value in schema["enum"])
    if "anyOf" in schema:
        return " | ".join(dict.fromkeys(type_of(item, names) for item in schema["anyOf"]))
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(dict.fromkeys(type_of({**schema, "type": one}, names) for one in kind))
    if kind == "null":
        return "null"
    if kind == "array":
        item = type_of(schema["items"], names) if schema.get("items") else "unknown"
        return f"({item})[]" if " " in item else f"{item}[]"
    if kind == "object" or kind is None:
        if schema.get("properties") and schema.get("additionalProperties") is False:
            required = set(schema.get("required", []))
            fields = (
                f"{key(k)}{'' if k in required else '?'}: {type_of(v, names)}"
                for k, v in schema["properties"].items()
            )
            return f"{{ {'; '.join(fields)} }}"
        values = schema.get("additionalProperties")
        inner = type_of(values, names) if isinstance(values, dict) else "unknown"
        return f"Record<string, {inner}>"
    return PLAIN[kind]


def key(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_]\w*", name) else json.dumps(name)


def main() -> int:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(), encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
