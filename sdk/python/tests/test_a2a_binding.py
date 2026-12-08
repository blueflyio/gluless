"""A2A execution binding: an imported A2A skill runs over the real wire (JSON-RPC,
upstream A2A SDK) under the same Limits, budgets and response validation as an
OpenAPI operation or an MCP tool. Both a v1.0 agent and a v0.3 agent."""

import socket
import threading
import time

import pytest

pytest.importorskip("a2a")
uvicorn = pytest.importorskip("uvicorn")
pytest.importorskip("starlette")

import httpx  # noqa: E402
from a2a.helpers import proto_helpers as ph  # noqa: E402
from a2a.server.agent_execution import AgentExecutor  # noqa: E402
from a2a.server.request_handlers import DefaultRequestHandlerV2  # noqa: E402
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes  # noqa: E402
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater  # noqa: E402
from a2a.types.a2a_pb2 import (  # noqa: E402
    TASK_STATE_SUBMITTED,
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentInterface,
    AgentSkill,
)
from google.protobuf.json_format import MessageToDict  # noqa: E402
from starlette.applications import Starlette  # noqa: E402

from gluless.bindings import UtilityResolver  # noqa: E402
from gluless.importers.a2a import EXTENSION_URI, A2AImporter  # noqa: E402
from gluless.models import Contract, Goal, Limit  # noqa: E402
from gluless.runtime import GluLessRuntime  # noqa: E402

TOKEN = "Bearer agent-only"


class OpsAgent(AgentExecutor):
    def __init__(self, world, calls):
        self.world, self.calls = world, calls

    async def execute(self, context, event_queue):
        skill = MessageToDict(context.message.metadata).get(EXTENSION_URI, {}).get("skill")
        self.calls.append(skill)
        await event_queue.enqueue_event(
            ph.new_task(context.task_id, context.context_id, TASK_STATE_SUBMITTED, history=[context.message])
        )
        task = TaskUpdater(event_queue, context.task_id, context.context_id)
        await task.start_work()
        if skill == "get-service":
            await task.add_artifact([ph.new_data_part({"service": dict(self.world["service"])})])
        elif skill == "restart-service":
            self.world["service"]["status"] = "up"
            await task.add_artifact([ph.new_data_part({"ok": True, "attempts": 1})])
        elif skill == "ask":
            await task.requires_input()
            return
        else:
            await task.failed()
            return
        await task.complete()

    async def cancel(self, context, event_queue):
        pass


class OpsServer:
    """An A2A agent over JSON-RPC that records every skill it was asked for and every Authorization header."""

    def __init__(self, protocol_version="1.0"):
        self.world = {"service": {"status": "down"}}
        self.calls, self.auth = [], []
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{self.port}/a2a"
        declared = {
            "get-service": {"side_effects": "read"},
            "restart-service": {"side_effects": "update"},
            "break": {"side_effects": "update"},
            "ask": {"side_effects": "update"},
        }
        card = AgentCard(
            name="Ops",
            description="Runs the service.",
            version="2.0.0",
            supported_interfaces=[
                AgentInterface(protocol_binding="JSONRPC", url=self.url, protocol_version=protocol_version)
            ],
            capabilities=AgentCapabilities(
                streaming=False, extensions=[AgentExtension(uri=EXTENSION_URI, params={"skills": declared})]
            ),
            default_input_modes=["application/json"],
            default_output_modes=["application/json"],
            skills=[AgentSkill(id=s, name=s, description=s, tags=["ops"]) for s in declared],
        )
        handler = DefaultRequestHandlerV2(OpsAgent(self.world, self.calls), InMemoryTaskStore(), card)
        routes = create_jsonrpc_routes(handler, "/a2a", enable_v0_3_compat=protocol_version.startswith("0."))
        app = Starlette(routes=routes + create_agent_card_routes(card))
        outer = self

        async def recording(scope, receive, send):
            if scope["type"] == "http" and scope["path"] == "/a2a":
                outer.auth.append(dict(scope["headers"]).get(b"authorization", b"").decode())
            await app(scope, receive, send)

        self.server = uvicorn.Server(uvicorn.Config(recording, host="127.0.0.1", port=self.port, log_level="error"))
        self.protocol_version = protocol_version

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
        card = httpx.get(f"http://127.0.0.1:{self.port}/.well-known/agent-card.json").json()
        if self.protocol_version.startswith("0."):
            # What a v0.3 agent publishes: one url and a top-level protocolVersion.
            card["url"], card["protocolVersion"] = self.url, self.protocol_version
        return {u.id: u for u in A2AImporter(namespace="Ops").import_card(card)}


def contract(utilities, *limits):
    return Contract(
        id="ops",
        goals=[Goal(id="up", expression="service.status == up")],
        limits=[Limit(id=f"l{i}", action_pattern=p) for i, p in enumerate(limits)],
        utilities=utilities,
    )


def run(c, **kwargs):
    return GluLessRuntime(c).execute_contract({}, server_url="http://127.0.0.1:9", **kwargs)


@pytest.mark.parametrize("version", ["1.0", "0.3.0"])
def test_an_allowed_a2a_skill_runs_over_the_wire_and_the_goal_is_proven(version):
    with OpsServer(version) as srv:
        u = srv.utilities()
        c = contract([u["Ops.skills.get_service"], u["Ops.skills.restart_service"]], "deny *", "allow read",
                     "allow Ops.skills.restart_service")
        result = run(c, server_headers={srv.url: {"Authorization": TOKEN}})
    assert result.status == "satisfied", result.failure
    assert srv.calls == ["get-service", "restart-service", "get-service"]
    assert set(srv.auth) == {TOKEN}  # only this agent's headers, never the HTTP API's


def test_a_denied_a2a_skill_is_never_sent():
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.skills.get_service"], u["Ops.skills.restart_service"]], "deny *", "allow read")
        result = run(c)
    assert result.status == "blocked"
    assert srv.calls == ["get-service"]


def test_approval_stops_before_the_a2a_message():
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.skills.get_service"], u["Ops.skills.restart_service"]], "deny *", "allow read",
                     "require approval for Ops.skills.restart_service")
        result = run(c)
    assert result.status == "waiting_for_approval"
    assert srv.calls == ["get-service"]


@pytest.mark.parametrize("skill", ["break", "ask"])
def test_a_task_that_does_not_complete_fails_the_run(skill):
    with OpsServer() as srv:
        u = srv.utilities()
        c = contract([u["Ops.skills.get_service"], u[f"Ops.skills.{skill}"]], "deny *", "allow read",
                     f"allow Ops.skills.{skill}")
        result = run(c)
    assert result.status == "failed"
    assert skill in srv.calls


def test_an_unreachable_agent_is_an_unanswered_call():
    with OpsServer() as srv:
        u = srv.utilities()
    res = UtilityResolver(timeout=2).resolve(u["Ops.skills.get_service"]).execute({})
    assert res["status_code"] == 0 and "error" in res
