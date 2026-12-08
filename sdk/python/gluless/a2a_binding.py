"""A2A execution binding: sends one message to an imported A2A skill through the
upstream A2A SDK (a2a-sdk, JSON-RPC).

GluLess owns no A2A transport. This binding hands `SendMessage` (`message/send`
for v0.3 agents, through the SDK's own compatibility transport) to the official
client, waits for the agent's answer, and maps it onto the same result shape the
HTTP binding returns, so Limits, budgets, response validation and evidence treat
an A2A skill exactly like an OpenAPI operation or an MCP tool.

Which skill: A2A messages carry no skill field, so the binding names it through
A2A's own extension mechanism, the same extension the importer reads
declarations from. The message lists the extension in `extensions` and carries
`metadata[EXTENSION_URI] = {"skill": "<skill id>"}`; the inputs travel as one
data part. An agent that ignores the extension still gets the inputs.

Security posture:
  * The message goes only to the server the Agent Card declared
    (`transport.servers`). A run's HTTP `server_url` never redirects it.
  * Auth headers come only from `server_headers[<that server>]`.
  * Every call has a timeout, and the call blocks until the agent answers.

Result mapping (A2A has no status line):
  * a completed task or a direct message -> status 200, body = the single data
    part, else the single text part (JSON-decoded when it is JSON), else the parts
  * any other task state (failed, rejected, canceled, input or auth required)
                                         -> status 500 with an error, so the run fails
  * no answer / no SDK                   -> status 0 with an error
"""
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from gluless.importers.a2a import EXTENSION_URI
from gluless.mcp_binding import _reason, _with_deadline

DEFAULT_TIMEOUT_SECONDS = 30.0
TASK_ERROR_STATUS = 500
CURRENT_PROTOCOL = "1.0"


@dataclass
class A2ASkillBinding:
    server: str
    skill: str
    protocol_version: str = CURRENT_PROTOCOL
    responses: Dict[str, Any] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    method: str = "SendMessage"

    @property
    def path(self) -> str:
        return self.skill

    def execute(self, inputs: Dict[str, Any]) -> Dict[str, Any]:
        try:
            import anyio
            import httpx
            from a2a.client import ClientConfig, ClientFactory
            from a2a.types.a2a_pb2 import (
                ROLE_USER,
                AgentCapabilities,
                AgentCard,
                AgentInterface,
                Message,
                Part,
                SendMessageRequest,
            )
        except ImportError:
            return {"status_code": 0, "body": {}, "error": "A2A binding unavailable: install gluless[a2a]"}

        card = AgentCard(
            supported_interfaces=[
                AgentInterface(protocol_binding="JSONRPC", url=self.server, protocol_version=self.protocol_version)
            ],
            capabilities=AgentCapabilities(),
        )
        request = SendMessageRequest(
            message=Message(
                message_id=str(uuid.uuid4()),
                role=ROLE_USER,
                parts=[Part(data=dict(inputs))],
                metadata={EXTENSION_URI: {"skill": self.skill}},
                extensions=[EXTENSION_URI],
            )
        )

        async def call() -> List[Any]:
            async with httpx.AsyncClient(headers=dict(self.headers), timeout=self.timeout) as http:
                client = ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(card)
                return [event async for event in client.send_message(request)]

        try:
            events = anyio.run(_with_deadline, call, self.timeout)
        except TimeoutError:
            return {"status_code": 0, "body": {}, "error": f"timeout after {self.timeout}s"}
        except Exception as e:  # noqa: BLE001 - any SDK or transport failure is an unanswered call
            return {"status_code": 0, "body": {}, "error": f"transport error: {_reason(e)}"}
        return _map_events(events)


def _map_events(events: List[Any]) -> Dict[str, Any]:
    from google.protobuf.json_format import MessageToDict

    if not events:
        return {"status_code": 0, "body": {}, "error": "A2A agent sent no answer"}
    last = MessageToDict(events[-1])
    if "message" in last:
        return {"status_code": 200, "body": _body(last["message"].get("parts", []))}
    task = last.get("task", {})
    state = task.get("status", {}).get("state", "TASK_STATE_UNSPECIFIED")
    parts = [p for a in task.get("artifacts", []) for p in a.get("parts", [])]
    if state != "TASK_STATE_COMPLETED":
        name = state.removeprefix("TASK_STATE_").lower()
        return {"status_code": TASK_ERROR_STATUS, "body": _body(parts), "error": f"A2A task ended {name}"}
    return {"status_code": 200, "body": _body(parts)}


def _body(parts: List[Dict[str, Any]]) -> Any:
    data = [p["data"] for p in parts if "data" in p]
    texts = [p["text"] for p in parts if "text" in p]
    if len(parts) == 1 and data:
        return _integral(data[0])
    if len(parts) == 1 and texts:
        return _maybe_json(texts[0])
    return [_integral(p) for p in parts]


def _integral(value: Any) -> Any:
    # A2A carries data as protobuf Struct, where every number is a double.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _integral(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_integral(v) for v in value]
    return value


def _maybe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def resolve_a2a(utility: Any, server_headers: Optional[Dict[str, Dict[str, str]]], timeout: float) -> A2ASkillBinding:
    t = utility.transport
    if not t.servers:
        raise ValueError(f"No A2A server declared for utility {utility.id}: import a card that names its URL")
    server = t.servers[0]
    version = str((utility.provenance or {}).get("protocol_version") or CURRENT_PROTOCOL)
    return A2ASkillBinding(
        server=server,
        skill=t.path,
        protocol_version=version,
        responses=t.responses,
        headers=dict((server_headers or {}).get(server, {})),
        timeout=timeout,
        method=t.method,
    )
