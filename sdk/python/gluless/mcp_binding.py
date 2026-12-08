"""MCP execution binding: calls an imported MCP tool through the upstream MCP SDK.

GluLess owns no MCP transport. This binding hands `tools/call` to the official
`mcp` client (Streamable HTTP) and maps its CallToolResult onto the same result
shape the HTTP binding returns, so Limits, budgets, response validation and
evidence treat an MCP tool exactly like an OpenAPI operation.

Security posture:
  * The tool is called only on the server its own source declared
    (`transport.servers`). A run's HTTP `server_url` never redirects an MCP call.
  * Auth headers come only from `server_headers[<that server>]`: headers meant for
    one server are never sent to another. Values never reach results or errors.
  * Every call has a timeout.

Result mapping (MCP has no status line):
  * a result                 -> status 200, body = structuredContent, else the
                                single text block (JSON-decoded when it is JSON),
                                else the content blocks
  * a tool error (isError)   -> status 500 with an error, so the run fails
  * no answer / no SDK       -> status 0 with an error (an infrastructure outcome)
"""
import json
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

DEFAULT_TIMEOUT_SECONDS = 30.0
TOOL_ERROR_STATUS = 500


@dataclass
class MCPToolBinding:
    server: str
    tool: str
    responses: Dict[str, Any] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    method: str = "tools/call"

    @property
    def path(self) -> str:
        return self.tool

    def execute(self, inputs: Dict[str, Any]) -> Dict[str, Any]:
        try:
            import anyio
            from mcp import Client
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        except ImportError:
            return {"status_code": 0, "body": {}, "error": "MCP binding unavailable: install gluless[mcp]"}

        async def call() -> Any:
            async with create_mcp_http_client(headers=dict(self.headers) or None) as http:
                transport = streamable_http_client(self.server, http_client=http)
                async with Client(transport, read_timeout_seconds=self.timeout) as client:
                    return await client.call_tool(self.tool, dict(inputs), read_timeout_seconds=self.timeout)

        try:
            result = anyio.run(_with_deadline, call, self.timeout)
        except TimeoutError:
            return {"status_code": 0, "body": {}, "error": f"timeout after {self.timeout}s"}
        except Exception as e:  # noqa: BLE001 - any SDK or transport failure is an unanswered call
            return {"status_code": 0, "body": {}, "error": f"transport error: {_reason(e)}"}
        return _map_result(result)


async def _with_deadline(fn, seconds: float) -> Any:
    import anyio

    with anyio.fail_after(seconds):
        return await fn()


def _reason(e: BaseException) -> str:
    # Unwrap exception groups from the SDK's task groups to the first real cause.
    while getattr(e, "exceptions", None):
        e = e.exceptions[0]
    return e.__class__.__name__


def _map_result(result: Any) -> Dict[str, Any]:
    content = [c.model_dump(mode="json", exclude_none=True) for c in (getattr(result, "content", None) or [])]
    structured = getattr(result, "structuredContent", None)
    if structured is None:
        structured = getattr(result, "structured_content", None)
    if structured is not None:
        body: Any = structured
    elif len(content) == 1 and content[0].get("type") == "text":
        body = _maybe_json(content[0].get("text", ""))
    else:
        body = content
    is_error = getattr(result, "isError", None)
    if is_error is None:
        is_error = getattr(result, "is_error", False)
    if is_error:
        return {"status_code": TOOL_ERROR_STATUS, "body": body, "error": "MCP tool returned an error"}
    return {"status_code": 200, "body": body}


def _maybe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def resolve_mcp(utility: Any, server_headers: Optional[Dict[str, Dict[str, str]]], timeout: float) -> MCPToolBinding:
    t = utility.transport
    if not t.servers:
        raise ValueError(f"No MCP server declared for utility {utility.id}: import it with the server's URL")
    server = t.servers[0]
    return MCPToolBinding(
        server=server,
        tool=t.path,
        responses=t.responses,
        headers=dict((server_headers or {}).get(server, {})),
        timeout=timeout,
    )
