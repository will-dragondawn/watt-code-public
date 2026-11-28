"""A service's function list -> catalog -> contract digest. Standard library only.

The scan process and the runtime both use this one implementation, so the
digest a runtime computes after a failed call is comparable with the one the
host recorded when the runtime was created. A catalog holds only what comes
straight from the service's schemas; names made up by the code generator never
appear in it.
"""

from __future__ import annotations

import hashlib
import json
import keyword
import re

CATALOG_VERSION = 1
BINDING_KINDS = ("mcp",)


class ContractError(Exception):
    """The function list cannot become a catalog; the message is the reason."""


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def function_name(tool: str) -> str:
    """The Python name of a service function: non-identifier characters become `_`."""
    name = re.sub(r"[^0-9A-Za-z_]", "_", tool)
    if not name or name[0].isdigit() or keyword.iskeyword(name):
        raise ContractError(f'function "{tool}" has no usable Python name')
    return name


def _camel(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.split("_"))


def _usable_title(schema: dict) -> str | None:
    title = schema.get("title")
    if isinstance(title, str) and title.isidentifier() and not keyword.iskeyword(title):
        return title
    return None


def build_catalog(service: str, description: str, tools: list[dict]) -> dict:
    """The catalog of one service.

    Each tool is the service's own listing entry: `name`, `description`,
    `inputSchema` and `outputSchema` (None when the service declares none).
    """
    functions: list[dict] = []
    types: dict[str, dict] = {}
    owners: dict[str, str] = {}

    def add_type(name: str, schema: dict, owner: str) -> None:
        known = types.get(name)
        if known is None:
            types[name] = schema
            owners[name] = owner
        elif _canonical(known) != _canonical(schema):
            raise ContractError(
                f'type "{name}" is defined differently by {owners[name]} and {owner}'
            )

    def add_root(name: str, schema: object, owner: str) -> None:
        if not isinstance(schema, dict):
            raise ContractError(f"{owner} has a schema that is not an object")
        root = {key: value for key, value in schema.items() if key != "$defs"}
        nested = schema.get("$defs") or {}
        if not isinstance(nested, dict):
            raise ContractError(f"{owner} has a $defs that is not an object")
        add_type(name, root, owner)
        for nested_name, nested_schema in nested.items():
            add_type(nested_name, nested_schema, owner)

    seen: dict[str, str] = {}
    for tool in tools:
        original = tool["name"]
        name = function_name(original)
        if name in seen:
            raise ContractError(
                f'functions "{seen[name]}" and "{original}" both become "{name}"'
            )
        seen[name] = original
        request = _camel(name) + "Request"
        add_root(request, tool.get("inputSchema"), f'function "{original}"')
        output = tool.get("outputSchema")
        response = None
        if output is not None:
            if not isinstance(output, dict):
                raise ContractError(
                    f'function "{original}" has a schema that is not an object'
                )
            response = _usable_title(output) or _camel(name) + "Response"
            add_root(response, output, f'function "{original}"')
        functions.append(
            {
                "name": name,
                "tool": original,
                "description": tool.get("description") or "",
                "request": request,
                "response": response,
                "binding": {"kind": "mcp"},
            }
        )
    return {
        "v": CATALOG_VERSION,
        "service": service,
        "description": description,
        "functions": functions,
        "types": types,
    }


def digest(catalog: dict) -> str:
    """The contract digest: SHA-256 over the functions (by name, no binding) and types."""
    functions = sorted(
        (
            {key: value for key, value in function.items() if key != "binding"}
            for function in catalog["functions"]
        ),
        key=lambda function: function["name"],
    )
    body = _canonical({"functions": functions, "types": catalog["types"]})
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
