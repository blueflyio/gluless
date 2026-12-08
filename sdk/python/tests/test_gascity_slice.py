"""G1 vertical slice against the Gas City Supervisor API.

Runs only when GLULESS_GASCITY_SLICE names a live supervisor as
"<host:port> <city> <session id>" (see conformance/harness/gascity). The
Utilities are imported from the pinned OpenAPI subset, so every response is
validated against the upstream schema the importer read.

One run proves: a read, a denied mutation that is never sent, an approval
round-trip bound to the contract and action digests, and completion judged on
state re-observed after the mutation, independent of any narration.
"""

import os
import sys
from pathlib import Path

import pytest

from gluless.importers.openapi import OpenAPIImporter
from gluless.models import Approval, ApprovalDecision, Contract, EvidencePolicy, EvidenceRequirement, Goal, Limit
from gluless.runstore import MemoryRunStore
from gluless.runtime import GluLessRuntime

sys.path.insert(0, str(Path(__file__).parent))
from test_gascity_roundtrip import FIXTURE, GASCITY_OVERRIDES  # noqa: E402

SLICE = os.environ.get("GLULESS_GASCITY_SLICE", "").split()
pytestmark = pytest.mark.skipif(len(SLICE) != 3, reason="GLULESS_GASCITY_SLICE not set")

NS = "GasCitySupervisorAPI"
READ = f"{NS}.city.session.read"
KILL = f"{NS}.city.session.kill"
HEADERS = {"X-GC-Request": "true"}


def _contract(kill_rule: str) -> Contract:
    utilities = {
        u.id: u
        for u in OpenAPIImporter(name_overrides=GASCITY_OVERRIDES).import_spec(
            FIXTURE.read_text(encoding="utf-8"), source_uri="gastownhall/gascity@02e0585 openapi.json"
        )
    }
    return Contract(
        id="gascity-session-stopped",
        utilities=[utilities[READ], utilities[KILL]],
        goals=[Goal(id="stopped", expression="running == false")],
        limits=[
            Limit(id="l0", action_pattern="deny *"),
            Limit(id="l1", action_pattern=f"allow {READ}"),
            Limit(id="l2", action_pattern=kill_rule),
            Limit(id="l3", action_pattern="budget calls 6"),
        ],
        evidence_requirements=[
            EvidenceRequirement(id="e1", assertion="response.status == 200"),
            EvidenceRequirement(id="e2", assertion="response.schema valid"),
            EvidenceRequirement(id="e3", assertion="running == false"),
        ],
        evidence_policy=EvidencePolicy(required=["e1", "e2", "e3"]),
    )


def _run(contract, store, run_id):
    server, city, session = SLICE
    inputs = {uid: {"cityName": city, "id": session} for uid in (READ, KILL)}
    rt = GluLessRuntime(contract, run_id=run_id)
    res = rt.execute_contract({}, server_url=f"http://{server}", utility_inputs=inputs, headers=HEADERS, run_store=store)
    return res, inputs


def test_g1_deny_then_approval_round_trip():
    store = MemoryRunStore()
    server, _, _ = SLICE

    # 1. deny: the kill is refused before I/O and the session keeps running
    denied, _ = _run(_contract(f"deny {KILL}"), store, "g1-deny")
    assert denied.status == "blocked", denied.failure
    assert [e["method"] for e in denied.invocations] == ["GET"]
    assert all(e["response_valid"] for e in denied.invocations)

    # 2. approval: the run stops before the kill and reports a bound action
    contract = _contract(f"require approval for {KILL}")
    waiting, inputs = _run(contract, store, "g1-approve")
    assert waiting.status == "waiting_for_approval", waiting.failure
    pending = waiting.pending_approval
    assert pending["utility"] == KILL and pending["contract"] == waiting.contract_ref

    approval = Approval(
        contract=pending["contract"], action=pending["action"], utility=KILL,
        decision=ApprovalDecision.APPROVED, approver="governor",
    )
    done = GluLessRuntime(contract, run_id="g1-approve").resume(
        approval, store, server_url=f"http://{server}", utility_inputs=inputs, headers=HEADERS
    )
    assert done.status == "satisfied", done.failure

    methods = [(e["method"], e["path"].rsplit("/", 1)[-1]) for e in done.invocations]
    assert ("POST", "kill") in methods and methods[-1][0] == "GET"  # re-observed after the kill
    assert all(e["response_valid"] for e in done.invocations)
    kinds = [ev.kind for ev in done.evidence]
    assert "mutation_action" in kinds and kinds[-1] == "evidence_check"
    assert done.budget["calls"]["used"] <= 6
