"""Budgets: tokens (metered from responses) and deadline (absolute wall-clock instant)."""
import json
from pathlib import Path

from gluless.budgets import BudgetAccount, BudgetExceededError, reported_tokens
from gluless.models import Contract
from gluless.runstore import MemoryRunStore
from gluless.runtime import GluLessRuntime
from gluless.verify import verify
from tests.test_conformance import ScriptedServer

SUITE = Path(__file__).resolve().parents[3] / "conformance" / "v0.1" / "dact"


def test_reported_tokens_shapes():
    assert reported_tokens({"usage": {"total_tokens": 12}}) == 12
    assert reported_tokens({"usage": {"input_tokens": 5, "output_tokens": 7}}) == 12
    assert reported_tokens({"usage": {"prompt_tokens": 5, "completion_tokens": 7}}) == 12
    assert reported_tokens({"usage": {"total_tokens": -1}}) is None
    assert reported_tokens({"usage": {"total_tokens": True}}) is None
    assert reported_tokens({"ok": True}) is None and reported_tokens("x") is None


def test_deadline_uses_the_injected_wall_clock():
    c = Contract.model_validate({"id": "c", "goals": [{"id": "g", "expression": "a == 1"}],
                                 "limits": [{"id": "l", "action_pattern": "budget deadline 1000"}],
                                 "utilities": [{"id": "S.r", "name": "r", "namespace": "S", "description": "", "type": "read", "side_effects": "read",
                                                "transport": {"type": "openapi", "method": "GET", "path": "/"}}]})
    now = [500]
    b = BudgetAccount.for_contract(c, wall_clock_ms=lambda: now[0])
    b.check(c.utilities[0])
    b.charge(c.utilities[0])
    assert b.report()["deadline"] == {"limit": 1000, "used": 500}
    now[0] = 1000
    try:
        b.check(c.utilities[0])
    except BudgetExceededError as e:
        assert "Deadline passed" in str(e)
    else:
        raise AssertionError("deadline must refuse at the instant")


def test_tokens_are_in_the_evidence_and_verify_resums_them():
    case = json.loads((SUITE / "tokens-budget-refuses-next-call-once-exhausted.json").read_text())
    contract = Contract.model_validate(case["contract"])
    # raise the ceiling so the run completes, then prove verify re-sums the same tokens
    contract = Contract.model_validate({**json.loads(contract.model_dump_json()), "limits": [
        {**lim, "action_pattern": "budget tokens 5000"} if lim["action_pattern"].startswith("budget tokens") else lim
        for lim in json.loads(contract.model_dump_json())["limits"]]})
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        result = GluLessRuntime(contract, run_id="tok").execute_contract({}, server_url=server.url, run_store=store)
    assert result.status == "satisfied", result.failure
    assert result.budget["tokens"]["used"] == 600 + 500 + 600
    record = store.load("tok")
    assert [e["source"].get("tokens") for e in record["evidence"] if e["kind"] in ("state_observation", "mutation_action")] == [600, 500, 600]
    assert verify(contract, record).verified
    # a record that under-reports is caught: the last observation claims to have started past the ceiling
    tight = Contract.model_validate({**json.loads(contract.model_dump_json()), "limits": [
        {**lim, "action_pattern": "budget tokens 1000"} if lim["action_pattern"].startswith("budget tokens") else lim
        for lim in json.loads(contract.model_dump_json())["limits"]]})
    rep = verify(tight, record)
    assert "BUDGET" in rep.failed or "CONTRACT_DIGEST" in rep.failed
