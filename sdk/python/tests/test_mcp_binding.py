"""MCP execution binding: an imported MCP tool runs over the real wire (Streamable
HTTP, upstream MCP SDK) under the same Limits, budgets and response validation
as an OpenAPI operation."""

import socket
import threading
import time

import pytest

pytest.importorskip("mcp")
uvicorn = pytest.importorskip("uvicorn")

import anyio  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.server import MCPServer  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

from gluless.bindings import UtilityResolver  # noqa: E402
from gluless.importers.mcp import MCPImporter  # noqa: E402
from gluless.models import Contract, Goal, Limit  # noqa: E402
from gluless.runtime import GluLessRuntime  # noqa: E402

TOKEN = "Bearer mcp-only"


class OpsServer:
    """A small MCP server over Streamable HTTP that records every call and header."""

    def __init__(self):
        self.world = {"service": {"status": "down"}}
        self.calls = []
        self.auth = []
        mcp = MCPServer("ops", version="2.0.0")

        @mcp.tool(name="get-service", annotations=ToolAnnotations(readOnlyHint=True))
        def get_service() -> dict:
            """Read the service state."""
            self.calls.append("get-service")
            return {"service": dict(self.world["service"])}

        @mcp.tool(name="restart-service", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
        def restart_service() -> dict:
            """Restart the service."""
            self.calls.append("restart-service")
            self.world["service"]["status"] = "up"
            return {"ok": True}

        @mcp.tool(name="break", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
        def broken() -> dict:
            """Always fails."""
            self.calls.append("break")
            raise RuntimeError("boom")

        app = mcp.streamable_http_app()
        outer = self

        async def recording(scope, receive, send):
            if scope["type"] == "http":
                outer.auth.append(dict(scope["headers"]).get(b"authorization", b"").decode())
            await app(scope, receive, send)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self.server = uvicorn.Server(uvicorn.Config(recording, host="127.0.0.1", port=self.port, log_level="error"))
        self._app = app

    def __enter__(self):
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(5)

    def utilities(self):
        async def listing():
            async with Client(self.url) as client:
                return (await client.list_tools()).model_dump(mode="json", by_alias=True, exclude_none=True)

        tools_list = anyio.run(listing)
        self.calls.clear()
        self.auth.clear()
        return {
            u.id: u
            for u in MCPImporter(namespace="Ops", trust_annotations=True).import_tools(
                tools_list, server_info={"name": "ops", "version": "2.0.0"}, server_url=self.url
            )
        }


def contract(utilities, *limits):
    return Contract(
        id="ops",
        goals=[Goal(id="up", expression="service.status == up")],
        limits=[Limit(id=f"l{i}", action_pattern=p) for i, p in enumerate(limits)],
        utilities=utilities,
    )


def run(c, **kwargs):
    return GluLessRuntime(c).execute_contract({}, server_url="http://127.0.0.1:9", **kwargs)


def test_an_allowed_mcp_tool_runs_over_the_wire_and_the_goal_is_proven():
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.tools.get_service"], u["Ops.tools.restart_service"]], "deny *", "allow read",
                     "allow Ops.tools.restart_service")
        result = run(c, server_headers={srv.url: {"Authorization": TOKEN}})
    assert result.status == "satisfied", result.failure
    assert srv.calls == ["get-service", "restart-service", "get-service"]
    assert set(srv.auth) == {TOKEN}  # only this server's headers, never the HTTP API's


def test_a_denied_mcp_tool_is_never_called():
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.tools.get_service"], u["Ops.tools.restart_service"]], "deny *", "allow read")
        result = run(c)
    assert result.status == "blocked"
    assert srv.calls == ["get-service"]


def test_approval_stops_before_the_mcp_call():
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.tools.get_service"], u["Ops.tools.restart_service"]], "deny *", "allow read",
                     "require approval for Ops.tools.restart_service")
        result = run(c)
    assert result.status == "waiting_for_approval"
    assert srv.calls == ["get-service"]


def test_a_tool_error_fails_the_run():
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.tools.get_service"], u["Ops.tools.break"]], "deny *", "allow read",
                     "allow Ops.tools.break")
        result = run(c)
    assert result.status == "failed"
    assert "break" in srv.calls


def test_an_unreachable_mcp_server_is_an_unanswered_call():
    with OpsServer() as srv:
        u = srv.utilities()
    binding = UtilityResolver(timeout=2).resolve(u["Ops.tools.get_service"])
    res = binding.execute({})
    assert res["status_code"] == 0 and "error" in res
