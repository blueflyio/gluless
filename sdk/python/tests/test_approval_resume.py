"""Approval resume bound to the contract digest, with persisted run state (ABD)."""

import json
from pathlib import Path

import pytest
from test_conformance import ScriptedServer

from gluless import ir
from gluless.models import Approval, ApprovalDecision, Contract
from gluless.runstore import FileRunStore, MemoryRunStore
from gluless.runtime import ApprovalBindingError, GluLessRuntime

CASE = Path(__file__).resolve().parents[3] / "conformance" / "v0.1" / "dact" / "approval-stops-before-call.json"


@pytest.fixture()
def case():
    return json.loads(CASE.read_text(encoding="utf-8"))


@pytest.fixture()
def contract(case):
    return Contract.model_validate(case["contract"])


def _approval(pending, decision=ApprovalDecision.APPROVED, **override):
    fields = {
        "contract": pending["contract"],
        "action": pending["action"],
        "utility": pending["utility"],
        "decision": decision,
        "approver": "governor",
    }
    fields.update(override)
    return Approval(**fields)


def _stop(contract, server, store, run_id="r1", inputs=None):
    rt = GluLessRuntime(contract, run_id=run_id)
    res = rt.execute_contract({}, server_url=server.url, run_store=store, utility_inputs=inputs)
    assert res.status == "waiting_for_approval"
    return res


def test_waiting_reports_a_digest_bound_pending_action(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        res = _stop(contract, server, store)
    p = res.pending_approval
    assert p["contract"] == ir.contract_id_ref(contract) == res.contract_ref
    assert p["action"].startswith("sha256:") and p["utility"] == "Svc.service.restart"
    assert store.load("r1")["status"] == "waiting_for_approval"
    assert server.calls == ["GET /service"]


def test_bound_approval_resumes_sends_once_and_reobserves(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        res = GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
    assert res.status == "satisfied", res.failure
    assert server.calls == ["GET /service", "GET /service", "POST /service/restart", "GET /service"]
    assert res.approvals[0]["action"] == pending["action"] and res.approvals[0]["digest"].startswith("sha256:")
    assert any(d["reason"].startswith("Approved:") for d in res.limit_decisions)
    assert store.load("r1")["status"] == "satisfied"


@pytest.mark.parametrize(
    "override,match",
    [
        ({"contract": "c@sha256:" + "0" * 64}, "another contract"),
        ({"action": "sha256:" + "0" * 64}, "another action"),
    ],
)
def test_unbound_approval_sends_nothing_and_run_stays_waiting(case, contract, override, match):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        with pytest.raises(ApprovalBindingError, match=match):
            GluLessRuntime(contract, run_id="r1").resume(_approval(pending, **override), store, server_url=server.url)
        assert server.calls == ["GET /service"]
        assert store.load("r1")["status"] == "waiting_for_approval"
        # the correct approval still works afterwards
        res = GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
    assert res.status == "satisfied"


def test_changed_contract_cannot_resume(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        widened = contract.model_copy(update={"limits": [*contract.limits]})
        widened.limits[0] = widened.limits[0].model_copy(update={"description": "edited after approval request"})
        assert ir.digest(widened) != ir.digest(contract)
        with pytest.raises(ApprovalBindingError, match="contract differs"):
            GluLessRuntime(widened, run_id="r1").resume(_approval(pending), store, server_url=server.url)
        assert server.calls == ["GET /service"]


def test_approval_is_single_use(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
        before = list(server.calls)
        with pytest.raises(ApprovalBindingError, match="not waiting"):
            GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
        assert server.calls == before


def test_denied_approval_blocks_without_sending(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        res = GluLessRuntime(contract, run_id="r1").resume(
            _approval(pending, ApprovalDecision.DENIED), store, server_url=server.url
        )
    assert res.status == "blocked"
    assert server.calls == ["GET /service"]
    assert store.load("r1")["status"] == "blocked"


def test_changed_inputs_need_a_new_approval(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store, inputs={"Svc.service.restart": {"force": False}}).pending_approval
        res = GluLessRuntime(contract, run_id="r1").resume(
            _approval(pending), store, server_url=server.url, utility_inputs={"Svc.service.restart": {"force": True}}
        )
    assert res.status == "waiting_for_approval"
    assert res.pending_approval["action"] != pending["action"]
    assert "POST /service/restart" not in server.calls


def test_world_that_converged_while_waiting_needs_no_action(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        server.world["service"]["status"] = "up"
        res = GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
    assert res.status == "satisfied"
    assert "POST /service/restart" not in server.calls


def test_file_store_survives_a_new_process(case, contract, tmp_path):
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, FileRunStore(str(tmp_path)), run_id="run-7").pending_approval
        fresh_store = FileRunStore(str(tmp_path))  # nothing shared but the directory
        res = GluLessRuntime(contract, run_id="run-7").resume(_approval(pending), fresh_store, server_url=server.url)
    assert res.status == "satisfied"
    # observed before stopping, approval joins the ledger, re-observed on resume, acted, observed again, judged
    assert [e.kind for e in res.evidence] == [
        "state_observation", "approval", "state_observation", "mutation_action", "state_observation", "evidence_check"
    ]


def test_file_store_rejects_unsafe_run_ids(tmp_path):
    with pytest.raises(ValueError):
        FileRunStore(str(tmp_path)).save("../escape", {})


def test_snapshot_without_evidence_format_is_refused_before_io(case, contract):
    """Version gate: a run recorded before evidence format 2 never resumes into a mixed record."""
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        state = store.load("r1")
        for ev in state["evidence"]:
            del ev["provenance"]["evidence_format"]
        store.save("r1", state)
        with pytest.raises(ApprovalBindingError, match="evidence format None"):
            GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
        assert server.calls == ["GET /service"]
        assert store.load("r1")["status"] == "waiting_for_approval"


@pytest.mark.parametrize("marker", ["1", "2", 3, "", None])
def test_snapshot_with_another_evidence_format_is_refused(case, contract, marker):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        state = store.load("r1")
        state["evidence"][0]["provenance"]["evidence_format"] = marker
        store.save("r1", state)
        with pytest.raises(ApprovalBindingError, match="evidence format"):
            GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
        assert server.calls == ["GET /service"]


def test_snapshot_with_malformed_evidence_is_refused(case, contract):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        state = store.load("r1")
        state["evidence"].append("not an item")
        store.save("r1", state)
        with pytest.raises(ApprovalBindingError, match="evidence format"):
            GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)


@pytest.mark.parametrize("edit", [
    lambda s: s.__setitem__("evidence", "x"),
    lambda s: s.__setitem__("evidence", {"a": 1}),
    lambda s: s.__setitem__("evidence", None),
    lambda s: s.__setitem__("evidence", 5),
    lambda s: s.__setitem__("step", 1.5),
    lambda s: s.__setitem__("step", "1"),
    lambda s: s.__setitem__("budget", {"spend": None}),
    lambda s: s.__setitem__("budget", {"calls": True}),
    lambda s: s.__setitem__("budget", "x"),
], ids=["evidence-str", "evidence-obj", "evidence-null", "evidence-num", "step-float", "step-str",
        "spend-null", "calls-bool", "budget-str"])
def test_malformed_snapshot_is_refused_before_io(case, contract, edit):
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        pending = _stop(contract, server, store).pending_approval
        state = store.load("r1")
        edit(state)
        store.save("r1", state)
        with pytest.raises(ApprovalBindingError):
            GluLessRuntime(contract, run_id="r1").resume(_approval(pending), store, server_url=server.url)
        assert server.calls == ["GET /service"]
        assert store.load("r1")["status"] == "waiting_for_approval"
