"""The protocol leg of a service call: MCP 2026-07-28 (stateless) over HTTP.

Two actions, each one POST per request: `tools/list` and `tools/call`. There is
no handshake and no session. Every request opens its own connection and closes
it; nothing is kept between calls, nothing is retried, and no timeout is set
(the caller limits time with `asyncio.wait_for`).

Every request goes to the host's relay (service-relay): a unix socket, path
`/<runtime id>/<service>/<registration id>` (a scan process has no runtime id
and leaves that part out). The relay adds the registered headers and the
caller's session id, and passes the request and the response through unchanged.
"""

from __future__ import annotations

import base64
import json
import re

PROTOCOL_VERSION = "2026-07-28"
INPUT_REQUIRED = "the service asked for more input, which is not supported"

_META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
}
SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
# Where a service hands out its instructions (service-instructions R1).
INSTRUCTIONS_KEY = "com.dragon-dawn-workshop/instructions"
_HEADER_SAFE = re.compile(r"[\x20-\x7E]*")
_ENCODED = re.compile(r"=\?base64\?.*\?=")


class McpError(Exception):
    """The service answered, but not with a usable result; the message says why."""


def _header_value(value: str) -> str:
    """A header value as the specification encodes it: plain ASCII as it is, else base64."""
    if (
        _HEADER_SAFE.fullmatch(value)
        and value == value.strip()
        and not _ENCODED.fullmatch(value)
    ):
        return value
    return f"=?base64?{base64.b64encode(value.encode()).decode('ascii')}?="


async def _from_stream(response) -> object:
    """The JSON-RPC response of an event stream; notifications before it are skipped."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            message = json.loads("\n".join(data))
            data = []
            if isinstance(message, dict) and "method" not in message:
                return message
    raise McpError("the event stream ended without a response")


# (relay socket path, runtime id or None for a scan, service name, registration id)
Address = tuple[str, str | None, str, str]


async def _request(
    address: Address, method: str, params: dict, name: str | None = None
) -> dict:
    import httpx2

    socket_path, runtime, service, registration = address
    url = f"http://relay/{service}/{registration}"
    if runtime is not None:
        url = f"http://relay/{runtime}/{service}/{registration}"

    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = _header_value(name)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {**params, "_meta": _META},
    }
    transport = httpx2.AsyncHTTPTransport(uds=socket_path)
    async with httpx2.AsyncClient(transport=transport, timeout=None) as client:
        async with client.stream("POST", url, json=body, headers=headers) as response:
            kind = response.headers.get("content-type", "").partition(";")[0]
            if kind.strip().lower() == "text/event-stream":
                message = await _from_stream(response)
            else:
                try:
                    message = json.loads(await response.aread())
                except ValueError:
                    message = None
            if not isinstance(message, dict) or not (
                "result" in message or "error" in message
            ):
                # Not JSON-RPC: the HTTP status is all there is to report.
                response.raise_for_status()
                raise McpError("the response is not a JSON-RPC response")
    error = message.get("error")
    if error is not None:
        text = error.get("message") if isinstance(error, dict) else None
        raise McpError(str(text or error))
    result = message["result"]
    if not isinstance(result, dict):
        raise McpError("the result is not an object")
    kind = result.get("resultType", "complete")
    if kind == "input_required":
        raise McpError(INPUT_REQUIRED)
    if kind != "complete":
        raise McpError(f'the result has an unknown resultType "{kind}"')
    return result


async def list_tools(address: Address) -> tuple[list[dict], dict]:
    """Every tool the service lists, and the `_meta` of the last page; {} when it sent none or not an object."""
    tools: list[dict] = []
    params: dict = {}
    while True:
        result = await _request(address, "tools/list", params)
        tools.extend(result.get("tools") or [])
        if "nextCursor" not in result:
            meta = result.get("_meta")
            return tools, meta if isinstance(meta, dict) else {}
        params = {"cursor": result["nextCursor"]}


async def call_tool(address: Address, name: str, arguments: dict) -> dict:
    """The result of one `tools/call`."""
    return await _request(
        address, "tools/call", {"name": name, "arguments": arguments}, name
    )
