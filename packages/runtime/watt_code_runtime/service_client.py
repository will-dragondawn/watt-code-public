"""`svc`: registered services as typed async Python functions.

A generated service module (`svc.<name>`) calls `call` here, which sends the
request through `mcp_http`: one connection per call, nothing kept between
calls. A failed call raises `ToolError` carrying the service's or the client's
own words, and then compares the service's contract digest with the one
recorded when this runtime was created. An awaited call is cancelled after
DIRECT_CALL_LIMIT_SECONDS; a call running on the background loop (inside a
coroutine given to `svc_bg`) has no limit.

httpx2 and pydantic are imported when first needed, so a runtime with no
services starts without them.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types as module_types
from typing import TYPE_CHECKING, Callable

import background_calls
import contract
import mcp_http
from output import ModelVisibleError

if TYPE_CHECKING:
    from pydantic import BaseModel

MANIFEST_VERSION = 2
NOT_REGISTERED = 'service "{service}" is not registered'
STALE_TEMPLATE = (
    '\nThe contract of service "{service}" has changed since this runtime was created; '
    "its functions and types here are out of date. "
    "Tell the user to switch this session to a new runtime."
)
NO_STRUCTURED_RESULT = "the service returned no structured result"
DIRECT_CALL_LIMIT_SECONDS = 60
DIRECT_LIMIT_TEMPLATE = (
    "svc.ToolError: {label}: no result within {seconds} seconds. "
    "The call was cancelled; whether the service finished it is unknown. "
    "Run a call this slow with svc_bg(...) and then the wait tool."
)

# name -> {"address", "digest"} from the manifest; name -> catalog of the imported services.
_services: dict[str, dict] = {}
_catalogs: dict[str, dict] = {}
_paths: dict[str, str] = {}
_hidden: dict[str, dict[str, module_types.ModuleType]] = {}
_allowed: frozenset[str] = frozenset()
_on_stale: Callable[[str], None] = lambda service: None  # noqa: E731
# Services of the manifest that could not be bound, as "<name>: <reason>".
skipped: list[str] = []


class ToolError(ModelVisibleError):
    """A failed service call. Its text is `svc.ToolError: <service>.<function>: <detail>`."""


class RequestTypeError(TypeError, ModelVisibleError):
    """The argument is not the function's request type; nothing was sent."""


class _Failed(Exception):
    """A failure this module found itself; the message is the detail."""


def _texts(result: dict) -> str:
    return "\n".join(
        block["text"]
        for block in result.get("content") or []
        if block.get("type") == "text"
    )


def _detail(error: BaseException) -> str:
    """The original words of a failure; an exception group gives each member's."""
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_detail(member) for member in error.exceptions)
    return str(error) or type(error).__name__


async def call(
    service: str,
    tool: str,
    request_type: type[BaseModel],
    request: object,
    response_type: type[BaseModel] | None,
):
    label = f"{service}.{contract.function_name(tool)}"
    if not isinstance(request, request_type):
        expected = request_type.__name__
        article = "an" if expected[:1] in "AEIOU" else "a"
        raise RequestTypeError(
            f"TypeError: {label}() takes {article} {expected}, not {type(request).__name__}"
        )
    if service not in _allowed:
        raise ToolError(
            f"svc.ToolError: {label}: " + NOT_REGISTERED.format(service=service)
        )
    arguments = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
    # One deadline for the call and for the contract comparison after a failure.
    deadline = (
        None
        if background_calls.in_background.get()
        else asyncio.get_running_loop().time() + DIRECT_CALL_LIMIT_SECONDS
    )
    try:
        async with asyncio.timeout_at(deadline):
            return await _send(service, tool, arguments, response_type)
    except _Failed as failed:
        text = f"svc.ToolError: {label}: {failed}"
    except TimeoutError:
        # Only the limit raises it: _send turns every failure into a _Failed.
        # No contract comparison here: the service is most likely still hanging.
        raise ToolError(
            DIRECT_LIMIT_TEMPLATE.format(label=label, seconds=DIRECT_CALL_LIMIT_SECONDS)
        ) from None
    try:
        async with asyncio.timeout_at(deadline):
            if await contract_changed(service):
                text += STALE_TEMPLATE.format(service=service)
    except TimeoutError:
        pass  # the service's own answer is known; only the comparison ran out of time
    raise ToolError(text)


async def _send(
    service: str,
    tool: str,
    arguments: dict,
    response_type: type[BaseModel] | None,
):
    try:
        from pydantic import ValidationError

        result = await mcp_http.call_tool(
            _services[service]["address"], tool, arguments
        )
        if result.get("isError"):
            raise _Failed(_texts(result))
        if response_type is None:
            return _texts(result)
        if result.get("structuredContent") is None:
            raise _Failed(NO_STRUCTURED_RESULT)
        try:
            return response_type.model_validate(result["structuredContent"])
        except ValidationError as invalid:
            raise _Failed(
                "; ".join(
                    f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                    for item in invalid.errors(include_input=False)
                )
            ) from None
    except Exception as error:  # noqa: BLE001 - every failure of a call is a ToolError
        raise _Failed(_detail(error)) from None


async def contract_changed(service: str) -> bool:
    """Whether the service's contract differs from the one this runtime was created with."""
    try:
        tools, _ = await mcp_http.list_tools(_services[service]["address"])
    except Exception:  # noqa: BLE001 - a failed comparison says nothing
        return False
    try:
        current = contract.digest(contract.build_catalog(service, "", tools))
    except contract.ContractError:
        current = None  # no longer a usable contract, so not the recorded one
    if current == _services[service]["digest"]:
        return False
    _on_stale(service)
    return True


def bind_svc(
    manifest_path: str, on_stale: Callable[[str], None]
) -> module_types.ModuleType:
    global _on_stale, _allowed
    with open(manifest_path, encoding="utf-8") as handle:
        manifest = json.load(handle)
    if manifest.get("v") != MANIFEST_VERSION:
        raise ValueError(f"service manifest {manifest_path} has an unsupported version")
    if not isinstance(manifest.get("runtimeId"), str):
        raise ValueError(f"service manifest {manifest_path} has no runtime id")
    _on_stale = on_stale
    svc = module_types.ModuleType("svc", "Services registered by the user.")
    svc.__path__ = [entry["path"] for entry in manifest["services"]]
    svc.help = help
    svc.ToolError = ToolError
    sys.modules["svc"] = svc
    for entry in manifest["services"]:
        name = entry["name"]
        try:
            with open(f"{entry['path']}/catalog.json", encoding="utf-8") as handle:
                catalog = json.load(handle)
            if catalog.get("v") != contract.CATALOG_VERSION:
                raise ValueError("the catalog has an unsupported version")
            for function in catalog["functions"]:
                if function["binding"].get("kind") not in contract.BINDING_KINDS:
                    raise ValueError(
                        f'function "{function["name"]}" has an unknown binding kind'
                    )
            _services[name] = {
                "address": (
                    entry["relay"],
                    manifest["runtimeId"],
                    name,
                    entry["registrationId"],
                ),
                "digest": entry["digest"],
            }
            setattr(svc, name, importlib.import_module(f"svc.{name}"))
            _catalogs[name] = catalog
            _paths[name] = entry["path"]
        except Exception as error:  # noqa: BLE001 - one broken service must not stop the rest
            _services.pop(name, None)
            skipped.append(f"{name}: {type(error).__name__}: {error}")
    _allowed = frozenset(_catalogs)
    return svc


def set_allowed(names: list[str]) -> None:
    """Use this cell's list while keeping the original modules and typed functions."""
    global _allowed
    allowed = frozenset(names).intersection(_catalogs)
    svc = sys.modules["svc"]
    for name in _paths:
        key = f"svc.{name}"
        if name in allowed:
            modules = _hidden.pop(name, None)
            if modules is not None:
                sys.modules.update(modules)
                setattr(svc, name, modules[key])
        else:
            if hasattr(svc, name):
                delattr(svc, name)
            removed = {
                entry: sys.modules.pop(entry)
                for entry in sys.modules.copy()
                if entry == key or entry.startswith(f"{key}.")
            }
            if key in removed and name not in _hidden:
                _hidden[name] = removed
    svc.__path__ = [path for name, path in _paths.items() if name in allowed]
    _allowed = allowed


# --- svc.help -----------------------------------------------------------------

_SCHEMA_TYPES = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "array": "list",
    "object": "dict",
    "null": "None",
}


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _hint(prop: dict) -> str:
    ref = prop.get("$ref")
    if ref:
        return ref.rsplit("/", 1)[-1]
    all_of = prop.get("allOf")
    if all_of and len(all_of) == 1 and "$ref" in all_of[0]:
        return all_of[0]["$ref"].rsplit("/", 1)[-1]
    variants = prop.get("anyOf") or prop.get("oneOf")
    if variants:
        return " | ".join(dict.fromkeys(_hint(variant) for variant in variants))
    enum = prop.get("enum")
    if enum is not None:
        return f"Literal[{', '.join(repr(value) for value in enum)}]"
    schema_type = prop.get("type", "Any")
    if isinstance(schema_type, list):
        return " | ".join(_hint({**prop, "type": item}) for item in schema_type)
    if schema_type == "array":
        return f"list[{_hint(prop.get('items', {}))}]"
    if schema_type == "object":
        additional = prop.get("additionalProperties")
        if additional and isinstance(additional, dict):
            return f"dict[str, {_hint(additional)}]"
        return "dict"
    return _SCHEMA_TYPES.get(schema_type, "Any")


def _field_line(name: str, prop: dict, required: set[str]) -> str:
    hint = _hint(prop)
    constraints: list[str] = []
    description = prop.get("description")
    if description:
        constraints.append(f'description="{_escape(description)}"')
    for keyword, key in (
        ("max_length", "maxLength"),
        ("min_length", "minLength"),
        ("ge", "minimum"),
        ("le", "maximum"),
        ("gt", "exclusiveMinimum"),
        ("lt", "exclusiveMaximum"),
    ):
        value = prop.get(key)
        if value is not None:
            constraints.append(f"{keyword}={value}")
    pattern = prop.get("pattern")
    if pattern:
        constraints.append(f'pattern=r"{pattern}"')
    if name not in required and "None" not in hint.split(" | "):
        hint = f"{hint} | None"
    if constraints:
        return f"    {name}: {hint} = Field({', '.join(constraints)})"
    return f"    {name}: {hint}"


def _docstring(text: str) -> str:
    return '    """' + text.replace("\n", "\n    ") + '"""'


def _type_stub(name: str, schema: dict) -> str:
    lines = [f"class {name}(BaseModel):"]
    if schema.get("description"):
        lines.append(_docstring(schema["description"]))
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    lines.extend(
        _field_line(field, prop, required) for field, prop in properties.items()
    )
    if len(lines) == 1:
        lines.append("    ...")
    return "\n".join(lines)


def _references(schema: object, types: dict) -> list[str]:
    """Type names a schema refers to, in order of appearance."""
    found: list[str] = []
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str) and ref.rsplit("/", 1)[-1] in types:
            found.append(ref.rsplit("/", 1)[-1])
        for value in schema.values():
            found.extend(_references(value, types))
    elif isinstance(schema, list):
        for value in schema:
            found.extend(_references(value, types))
    return found


def _with_nested(roots: list[str], types: dict, nested: bool) -> list[str]:
    """The roots, then (when asked) the types they reach, nearest first, each once."""
    order = list(dict.fromkeys(roots))
    level = order
    while nested and level:
        level = [
            name
            for name in dict.fromkeys(
                ref for parent in level for ref in _references(types[parent], types)
            )
            if name not in order
        ]
        order.extend(level)
    return order


def _signature(function: dict) -> str:
    return (
        f"async def {function['name']}(request: {function['request']})"
        f" -> {function['response'] or 'str'}"
    )


def _function_stub(function: dict) -> str:
    head = f"{_signature(function)}:"
    if function["description"]:
        return head + "\n" + _docstring(function["description"])
    return head + " ..."


def help(name: str | None = None, *, detail: bool = False) -> str:
    """What the registered services offer. Returns text; pass it to show_to_llm.

    Each level has a short form and, with detail=True, a longer one.
    """
    allowed = _allowed
    if name is None:
        if not allowed:
            return "No services are registered."
        lines = ["# namespaces"]
        for service, catalog in _catalogs.items():
            if service not in allowed:
                continue
            lines.append(service)
            if detail and catalog["description"]:
                lines.append("    " + catalog["description"].replace("\n", "\n    "))
        return "\n".join(lines)
    service, _, member = name.partition(".") if isinstance(name, str) else ("", "", "")
    if service not in allowed:
        return _unknown(name)
    catalog = _catalogs[service]
    types = catalog["types"]
    if not member:
        head = f"# svc.{service}"
        if detail:
            stubs = [_function_stub(function) for function in catalog["functions"]]
            return "\n\n".join([head + "\n" + stubs[0], *stubs[1:]]) if stubs else head
        return "\n".join(
            [head, *(function["name"] for function in catalog["functions"])]
        )
    for function in catalog["functions"]:
        if function["name"] == member:
            roots = [function["request"]]
            if function["response"]:
                roots.append(function["response"])
            blocks = [
                f"# from svc.{service} import {', '.join([member, *roots])}\n"
                + _function_stub(function)
            ]
            blocks.extend(
                _type_stub(item, types[item])
                for item in _with_nested(roots, types, detail)
            )
            return "\n\n".join(blocks)
    if member in types:
        blocks = [
            _type_stub(item, types[item])
            for item in _with_nested([member], types, detail)
        ]
        return f"# from svc.{service} import {member}\n" + "\n\n".join(blocks)
    return _unknown(name)


def _unknown(name: object) -> str:
    return (
        f'# "{name}" is not a namespace, function or type. '
        "svc.help() lists the namespaces."
    )
