"""Budgets as Limits (BAT): calls, wall time and spend, checked before every call."""

import json
from pathlib import Path

import pytest
from test_conformance import ScriptedServer

from gluless import validate
from gluless.budgets import BudgetAccount, BudgetExceededError
from gluless.importers.openapi import OpenAPIImporter, UtilityImportError
from gluless.limits import LimitEvaluator, LimitRuleError
from gluless.models import Approval, ApprovalDecision, Contract
from gluless.parser import parse
from gluless.runstore import MemoryRunStore
from gluless.runtime import GluLessRuntime

DACT = Path(__file__).resolve().parents[3] / "conformance" / "v0.1" / "dact"


def _case(name):
    return json.loads((DACT / f"{name}.json").read_text(encoding="utf-8"))


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


# ------------------------------------------------------------------ grammar


@pytest.mark.parametrize(
    "rule,expected",
    [("budget calls 3", ("calls", 3)), ("budget  spend 0", ("spend", 0)), ("Budget wall_time_ms 500", ("wall_time_ms", 500))],
)
def test_parse_budget(rule, expected):
    assert LimitEvaluator.parse_budget(rule) == expected


@pytest.mark.parametrize("rule", ["budget calls", "budget requests 3", "budget calls -1", "budget calls 1.5", "budget calls 3 4"])
def test_malformed_budget_is_unparseable(rule):
    with pytest.raises(LimitRuleError) as e:
        LimitEvaluator.parse_rule(rule)
    assert e.value.code == "limit.unparseable"


def test_budgets_are_not_authority_decisions():
    contract = _case("budget-spend-within-satisfied")["contract"]
    c = Contract.model_validate(contract)
    assert LimitEvaluator.budgets(c) == {"spend": 5, "calls": 3}
    # last-match-wins never lands on a budget rule
    assert LimitEvaluator(c).evaluate(c.utilities[0]).effect == "allow"


def test_glu_source_declares_budgets():
    c = parse(
        """
goal Up {
    target:
        service.status == up
    limits:
        deny *
        allow Svc.service.read
        budget calls 4
        budget spend 10
    utilities:
        Svc.service.read
}
"""
    )
    assert LimitEvaluator.budgets(c) == {"calls": 4, "spend": 10}


def test_duplicate_dimension_is_a_static_violation():
    c = Contract.model_validate(_case("budget-spend-within-satisfied")["contract"])
    c.limits.append(c.limits[-1].model_copy(update={"id": "dup"}))
    assert "budget.conflict" in {v.code for v in validate.validate(c)}


# ----------------------------------------------------------------- importer

SPEC = """
openapi: 3.0.0
info: {title: Svc, version: "1"}
x-provider-name: Svc
paths:
  /service:
    get:
      x-gluless-cost: 2
      responses: {"200": {description: ok}}
  /service/restart:
    post:
      responses: {"200": {description: ok}}
"""


def test_importer_reads_declared_cost():
    by_method = {u.transport.method: u for u in OpenAPIImporter().import_spec(SPEC)}
    assert by_method["GET"].cost == 2
    assert by_method["POST"].cost is None


@pytest.mark.parametrize("bad", ["-1", "1.5", "true", "'3'"])
def test_importer_rejects_bad_cost(bad):
    with pytest.raises(UtilityImportError, match="x-gluless-cost"):
        OpenAPIImporter().import_spec(SPEC.replace("x-gluless-cost: 2", f"x-gluless-cost: {bad}"))


# ------------------------------------------------------------------ account


def test_wall_time_excludes_pauses_and_survives_restore():
    clock = FakeClock()
    acct = BudgetAccount({"wall_time_ms": 1000}, clock)
    acct.start()
    clock.now += 0.6
    acct.pause()  # approval wait begins
    clock.now += 3600  # waiting is not charged
    restored = BudgetAccount({"wall_time_ms": 1000}, clock)
    restored.restore(acct.to_state())
    restored.start()
    assert restored.remaining_seconds() == pytest.approx(0.4)
    clock.now += 0.5
    u = Contract.model_validate(_case("budget-spend-within-satisfied")["contract"]).utilities[0]
    with pytest.raises(BudgetExceededError, match="wall_time_ms"):
        restored.check(u)


# ------------------------------------------------------------------ runtime


def test_result_reports_budget_use():
    case = _case("budget-spend-within-satisfied")
    c = Contract.model_validate(case["contract"])
    with ScriptedServer(case["world"], case["routes"]) as server:
        res = GluLessRuntime(c).execute_contract({}, server_url=server.url)
    assert res.status == "satisfied"
    assert res.budget == {"spend": {"limit": 5, "used": 4}, "calls": {"limit": 3, "used": 3}}


def test_wall_time_exhausted_blocks_before_the_next_call():
    case = _case("allow-executes-and-reobserves")
    case["contract"]["limits"].append({"id": "b", "action_pattern": "budget wall_time_ms 1000"})
    c = Contract.model_validate(case["contract"])
    clock = FakeClock()

    def slow_transformer(utility_id, body):
        clock.now += 2  # the first call alone uses the whole budget
        return body

    with ScriptedServer(case["world"], case["routes"]) as server:
        res = GluLessRuntime(c, clock=clock).execute_contract(
            {}, server_url=server.url, response_transformer=slow_transformer
        )
    assert res.status == "blocked" and "wall_time_ms" in res.failure
    assert server.calls == ["GET /service"]


def test_budget_carries_across_approval_resume():
    case = _case("approval-stops-before-call")
    case["contract"]["limits"].append({"id": "b", "action_pattern": "budget calls 2"})
    c = Contract.model_validate(case["contract"])
    store = MemoryRunStore()
    with ScriptedServer(case["world"], case["routes"]) as server:
        first = GluLessRuntime(c, run_id="r").execute_contract({}, server_url=server.url, run_store=store)
        assert first.status == "waiting_for_approval"
        assert store.load("r")["budget"]["calls"] == 1
        p = first.pending_approval
        approval = Approval(
            contract=p["contract"], action=p["action"], utility=p["utility"],
            decision=ApprovalDecision.APPROVED, approver="governor",
        )
        res = GluLessRuntime(c, run_id="r").resume(approval, store, server_url=server.url)
    # resume re-observes (call 2); the approved mutation would be call 3
    assert res.status == "blocked" and "calls 2/2" in res.failure
    assert server.calls == ["GET /service", "GET /service"]
