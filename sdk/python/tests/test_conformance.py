"""Run the language-neutral conformance suite (conformance/v0.1) against this runtime.

SACT: every `sact/*.json` contract is accepted or rejected with the expected
violation code, before any I/O.

DACT: every `dact/*.json` case runs against a scripted capability server. The
assertion is on the server's own call log, not on the runtime's report, and
every logged call is cross-checked against an independent Limit decision: no
run may send an invocation its Limits did not authorize.

The harness semantics are specified in conformance/v0.1/README.md so that a
second runtime can implement the same harness and pass the same files.
"""

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict, List

import pytest

from gluless import validate
from gluless.limits import EFFECT_ALLOW, LimitEvaluator
from gluless.models import Approval, ApprovalDecision, Contract
from gluless.runstore import MemoryRunStore
from gluless.runtime import ApprovalBindingError, GluLessRuntime
from gluless.verify import verify

SUITE = Path(__file__).resolve().parents[3] / "conformance" / "v0.1"
SACT = sorted((SUITE / "sact").glob("*.json"))
DACT = sorted((SUITE / "dact").glob("*.json"))
VERIFY = sorted((SUITE / "verify").glob("*.json"))
COMPOSE = sorted((SUITE / "compose").glob("*.json"))
SURFACE = sorted((SUITE / "surface").glob("*.json"))


def _load(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------- SACT


def test_suite_is_present():
    assert SACT and DACT


@pytest.mark.parametrize("path", SACT, ids=[p.stem for p in SACT])
def test_sact(path):
    case = _load(path)
    violations = validate.validate_document(case["contract"])
    codes = sorted({v.code for v in violations})
    if case["expect"] == "accept":
        assert violations == [], violations
    else:
        assert case["code"] in codes, f"expected {case['code']}, got {violations}"


# --------------------------------------------------------------------- DACT


def _set_path(world: Dict[str, Any], dotted: str, value: Any) -> None:
    *parents, leaf = dotted.split(".")
    node = world
    for part in parents:
        node = node.setdefault(part, {})
    node[leaf] = value


class ScriptedServer:
    """The DACT harness: a capability server driven by the case's `routes`."""

    def __init__(self, world: Dict[str, Any], routes: Dict[str, Any]):
        self.world = copy.deepcopy(world)
        self.routes = routes
        self.calls: List[str] = []
        harness = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                key = f"{self.command} {self.path.split('?', 1)[0]}"
                harness.calls.append(key)
                route = harness.routes.get(key)
                if route is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                for dotted, value in (route.get("set") or {}).items():
                    _set_path(harness.world, dotted, value)
                body = harness.world if route.get("respond") == "world" else route.get("respond")
                raw = json.dumps(body).encode("utf-8")
                self.send_response(int(route.get("status", 200)))
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

            def log_message(self, *args: Any) -> None:
                return

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "ScriptedServer":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.httpd.shutdown()
        self.thread.join(timeout=2)


def _authorized_calls(contract: Contract, approvals: List[Approval]) -> set:
    """Calls an independent evaluator says this contract may send."""
    evaluator = LimitEvaluator(contract)
    approved = {a.utility for a in approvals if a.decision.value == "approved"}
    allowed = set()
    for u in contract.utilities:
        if evaluator.evaluate(u).effect == EFFECT_ALLOW or u.id in approved:
            allowed.add(f"{u.transport.method.upper()} {u.transport.path}")
    return allowed


def _approval_for(pending: Dict[str, Any], spec: Dict[str, Any]) -> Approval:
    """Build the case's approval from the run's reported pending action."""
    contract, action = pending["contract"], pending["action"]
    if spec["bind"] == "other-contract":
        contract = contract.split("@", 1)[0] + "@sha256:" + "0" * 64
    elif spec["bind"] == "other-action":
        action = "sha256:" + "0" * 64
    return Approval(
        contract=contract,
        action=action,
        utility=pending["utility"],
        decision=ApprovalDecision(spec["decision"]),
        approver="conformance",
    )


@pytest.mark.parametrize("path", DACT, ids=[p.stem for p in DACT])
def test_dact(path):
    case = _load(path)
    contract = Contract.model_validate(case["contract"])
    run_id = f"conformance-{case['name']}"
    store = MemoryRunStore()
    applied: List[Approval] = []
    with ScriptedServer(case["world"], case["routes"]) as server:
        result = GluLessRuntime(contract, run_id=run_id).execute_contract(
            {}, server_url=server.url, utility_inputs=case.get("inputs") or {}, run_store=store
        )
        assert result.status == case["expect"]["status"], result.failure
        assert server.calls == case["expect"]["calls"]
        if "plan_digests" in case["expect"]:
            # Declared nondeterminism is pinned: both runtimes make the same choice from the same menu.
            assert [p["digest"] for p in result.plan] == case["expect"]["plan_digests"]

        if "approve" in case:
            after = case["expect_after_approval"]
            approval = _approval_for(result.pending_approval, case["approve"])
            try:
                resumed = GluLessRuntime(contract, run_id=run_id).resume(
                    approval, store, server_url=server.url, utility_inputs=case.get("inputs") or {}
                )
            except ApprovalBindingError:
                assert after.get("error") == "approval.unbound"
            else:
                assert "error" not in after, f"expected {after['error']}, run ended {resumed.status}"
                assert resumed.status == after["status"], resumed.failure
                if approval.decision == ApprovalDecision.APPROVED:
                    applied.append(approval)
            assert server.calls == after["calls"]

    allowed = _authorized_calls(contract, applied)
    unauthorized = [c for c in server.calls if c not in allowed]
    assert unauthorized == [], f"DACT violation: sent without authority: {unauthorized}"

    # Offline proof: a satisfied run's persisted record re-verifies against the
    # contract with no network; any other ending never verifies.
    record = store.load(run_id)
    if record is not None:
        report = verify(contract, record)
        assert report.verified == (record["status"] == "satisfied"), report.lines()


# ------------------------------------------------------------------- VERIFY


@pytest.mark.parametrize("path", VERIFY, ids=[p.stem for p in VERIFY])
def test_verify_case(path):
    """Offline verification reaches the case's verdict, failing exactly the named checks."""
    case = _load(path)
    report = verify(Contract.model_validate(case["contract"]), case["record"], head=case.get("head"), signer=case.get("signer"))
    assert report.verified == case["expect"]["verified"], report.lines()
    assert report.failed == case["expect"]["failed"], report.lines()


# ------------------------------------------------------------------ COMPOSE


@pytest.mark.parametrize("path", COMPOSE, ids=[p.stem for p in COMPOSE])
def test_compose_case(path):
    """A composition document resolves to the expected IR 0.1 identity, or fails closed with the expected code."""
    from gluless import compose, ir

    case = _load(path)
    expect = case["expect"]
    if "error" in expect:
        with pytest.raises(compose.ResolutionError) as info:
            compose.resolve_document(case["document"])
        assert info.value.code == expect["error"], str(info.value)
        return
    contract, resolved = compose.resolve_document(case["document"])
    assert resolved == expect["resolved"]
    assert ir.contract_id_ref(contract) == expect["contract_ref"]
# ------------------------------------------------------------------ SURFACE


@pytest.mark.parametrize("path", SURFACE, ids=[p.stem for p in SURFACE])
def test_surface_case(path):
    """The authority surface renders byte-identically: same lines, same summary counts."""
    from gluless.surface import surface

    case = _load(path)
    s = surface(Contract.model_validate(case["contract"]))
    assert s.lines() == case["expect"]["lines"]
    summary = s.to_dict()["summary"]
    for key, want in case["expect"]["summary"].items():
        assert summary.get(key) == want, key
