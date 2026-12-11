from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

PACKAGE_DIR = Path(__file__).resolve().parents[1]
# Inside the Datamoll monorepo the contract lives with the public docs; the
# public SDK repository carries a copy next to the package.
MONOREPO_OPENAPI_PATH = (
    PACKAGE_DIR.parents[2]
    / "web"
    / "docs"
    / "provider-api"
    / "methods"
    / "datamoll-external"
    / "openapi.yaml"
)
PACKAGE_OPENAPI_PATH = PACKAGE_DIR / "openapi" / "datamoll-external.yaml"
OPENAPI_PATH = (
    MONOREPO_OPENAPI_PATH if MONOREPO_OPENAPI_PATH.is_file() else PACKAGE_OPENAPI_PATH
)
OUTPUT_PATH = PACKAGE_DIR / "src" / "datamoll_provider" / "models.py"


def main() -> None:
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    schemas: dict[str, dict[str, Any]] = spec["components"]["schemas"]

    lines = [
        "from __future__ import annotations",
        "",
        "# This file was auto-generated from Datamoll External OpenAPI.",
        "# Do not edit by hand; run `python scripts/generate_models.py`.",
        "from typing import Any, Literal, TypeAlias",
        "",
        "from typing_extensions import NotRequired, Required, TypedDict",
        "",
    ]

    exported: list[str] = []
    for name, schema in schemas.items():
        exported.append(name)
        lines.extend(render_schema(name, schema))
        lines.extend(("", ""))

    lines.append("__all__ = [")
    lines.extend(f'    "{name}",' for name in exported)
    lines.append("]")
    lines.append("")

    OUTPUT_PATH.write_text("\n".join(lines), encoding="utf-8")


def render_schema(name: str, schema: dict[str, Any]) -> list[str]:
    schema_type = schema.get("type")

    if schema_type == "object" or "properties" in schema:
        return render_typeddict(name, schema)

    return [f"{name}: TypeAlias = {python_type(schema)}"]


def render_typeddict(name: str, schema: dict[str, Any]) -> list[str]:
    required = set(schema.get("required") or [])
    properties: dict[str, dict[str, Any]] = schema.get("properties") or {}
    lines = [f"class {name}(TypedDict, total=False):"]

    if not properties:
        lines.append("    pass")
        return lines

    for property_name, property_schema in properties.items():
        wrapper = "Required" if property_name in required else "NotRequired"
        lines.append(f"    {property_name}: {wrapper}[{python_type(property_schema)}]")

    return lines


def python_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        value = ref_name(schema["$ref"])
    elif "oneOf" in schema:
        value = union_type(schema["oneOf"])
    elif "anyOf" in schema:
        value = union_type(schema["anyOf"])
    elif "enum" in schema:
        value = literal_type(schema["enum"])
    else:
        schema_type = schema.get("type")
        if isinstance(schema_type, list):
            non_null = [item for item in schema_type if item != "null"]
            if len(non_null) == 1:
                nested = dict(schema)
                nested["type"] = non_null[0]
                value = python_type(nested)
                if "null" in schema_type:
                    value = nullable(value)
                return value
            return union_type([{"type": item} for item in schema_type])

        if schema_type == "string":
            value = "str"
        elif schema_type == "integer":
            value = "int"
        elif schema_type == "number":
            value = "float"
        elif schema_type == "boolean":
            value = "bool"
        elif schema_type == "array":
            value = f"list[{python_type(schema.get('items') or {'type': 'object'})}]"
        elif schema_type == "object":
            if "additionalProperties" in schema and isinstance(
                schema["additionalProperties"], dict
            ):
                value = f"dict[str, {python_type(schema['additionalProperties'])}]"
            else:
                value = "dict[str, Any]"
        else:
            value = "Any"

    if schema.get("nullable") and "None" not in value:
        return nullable(value)

    return value


def ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def union_type(schemas: list[dict[str, Any]]) -> str:
    values: list[str] = []
    for schema in schemas:
        value = python_type(schema)
        if value not in values:
            values.append(value)

    if not values:
        return "Any"

    if len(values) == 1:
        return values[0]

    return " | ".join(values)


def literal_type(values: list[Any]) -> str:
    rendered = []
    for value in values:
        if value is None:
            rendered.append("None")
        elif isinstance(value, str):
            rendered.append(json.dumps(value, ensure_ascii=False))
        else:
            rendered.append(repr(value))
    return f"Literal[{', '.join(rendered)}]"


def nullable(value: str) -> str:
    if "|" in value:
        return f"{value} | None"
    return f"{value} | None"


if __name__ == "__main__":
    main()
