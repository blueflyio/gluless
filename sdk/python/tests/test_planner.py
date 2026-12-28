"""Planners choose; the runtime disposes (NVA, CNA, MOPD, DND)."""

from typing import Any, Dict, List

import pytest

from gluless.models import Contract, Goal, Limit, SideEffectType, Utility, UtilityTransport, UtilityType
from gluless.planner import (
    AUTHORITY_ALLOW,
    CallablePlanner,
    FirstPlanner,
    GoalDirectedPlanner,
    goal_relevance,
)
from gluless.runstore import MemoryRunStore
from gluless.runtime import GluLessRuntime, LimitViolationError


def _read() -> Utility:
    return Utility(
        id="Svc.service.read",
        name="service.read",
        namespace="Svc",
        description="",
        type=UtilityType.READ,
        side_effects=SideEffectType.READ,
        transport=UtilityTransport(type="openapi", method="GET", path="/service"),
    )


def _mutation(name: str, response: Dict[str, Any] | None = None) -> Utility:
    return Utility(
        id=f"Svc.{name}",
        name=name,
        namespace="Svc",
        description="",
        type=UtilityType.MUTATION,
        side_effects=SideEffectType.UPDATE,
        transport=UtilityTransport(
            type="openapi",
            method="POST",
            path="/" + name.replace(".", "/"),
            responses={"200": response} if response else {},
        ),
    )


SERVICE_STATUS = {
    "type": "object",
    "properties": {"service": {"type": "object", "properties": {"status": {"type": "string"}}}},
}
CACHE = {"type": "object", "properties": {"cache": {"type": "object"}}}
GOAL = Goal(id="up", expression="service.status == up")


def _contract(mutations: List[Utility], limits: List[str]) -> Contract:
    return Contract(
        id="c",
        goals=[GOAL],
        limits=[Limit(id=f"l{i}", action_pattern=p) for i, p in enumerate(limits)],
        utilities=[_read(), *mutations],
    )


def _sets_up(state):
    return {"service": {"status": "up"}}


def _noop(state):
    return {}


def _mutations_sent(result) -> List[str]:
    return [i["utility"] for i in result.invocations if i["type"] == "mutation"]


def _run(contract, executors, planner=None, **kw):
    rt = GluLessRuntime(contract, planner=planner)
    return rt.execute_contract({"service": {"status": "down"}}, server_url=executors, **kw)


# ------------------------------------------------------------------ relevance


def test_goal_relevance_reads_the_declared_success_schema():
    unmet = [("up", "service.status == up")]
    assert goal_relevance(_mutation("service.restart", SERVICE_STATUS), unmet) == 2
    assert goal_relevance(_mutation("service.poke", {"type": "object", "properties": {"service": {}}}), unmet) == 1
    assert goal_relevance(_mutation("cache.flush", CACHE), unmet) == 0
    assert goal_relevance(_mutation("service.bare"), unmet) == 0


def test_goal_relevance_follows_allof():
    schema = {"allOf": [{"type": "object"}, SERVICE_STATUS]}
    assert goal_relevance(_mutation("service.restart", schema), [("up", "service.status == up")]) == 2


# ------------------------------------------------------------------- planners


def test_first_planner_skips_a_denied_mutation():
    c = _contract(
        [_mutation("service.restart"), _mutation("service.start")],
        ["deny Svc.service.restart", "allow Svc.service.start"],
    )
    res = _run(c, {"Svc.service.restart": _sets_up, "Svc.service.start": _sets_up})
    assert res.status == "satisfied"
    assert _mutations_sent(res) == ["Svc.service.start"]
    assert [m["utility"] for m in res.plan[0]["menu"]] == ["Svc.service.start"]


def test_all_denied_still_blocks_on_the_limit():
    c = _contract([_mutation("service.restart")], ["deny Svc.service.restart"])
    rt = GluLessRuntime(c, planner=GoalDirectedPlanner())
    with pytest.raises(LimitViolationError, match="deny Svc.service.restart"):
        rt.execute_contract({"service": {"status": "down"}}, server_url={"Svc.service.restart": _sets_up})
    assert [i["utility"] for i in rt.invocations if i["type"] == "mutation"] == [] and rt.plan == []


def test_goal_directed_takes_the_relevant_mutation_first():
    flush = _mutation("cache.flush", CACHE)
    restart = _mutation("service.restart", SERVICE_STATUS)
    c = _contract([flush, restart], ["allow Svc.*"])
    ex = {"Svc.cache.flush": _noop, "Svc.service.restart": _sets_up}
    # The first planner sends the irrelevant one until max_steps runs out.
    first = _run(c, ex, planner=FirstPlanner())
    assert first.status == "failed" and set(_mutations_sent(first)) == {"Svc.cache.flush"}
    res = _run(c, ex, planner=GoalDirectedPlanner())
    assert res.status == "satisfied"
    assert _mutations_sent(res) == ["Svc.service.restart"]
    assert res.plan[0]["planner"] == "goal-directed"


def test_goal_directed_moves_on_from_a_mutation_that_did_not_help():
    a = _mutation("service.kick", SERVICE_STATUS)
    b = _mutation("service.restart", SERVICE_STATUS)
    c = _contract([a, b], ["allow Svc.*"])
    res = _run(c, {"Svc.service.kick": _noop, "Svc.service.restart": _sets_up}, planner=GoalDirectedPlanner())
    assert res.status == "satisfied"
    assert _mutations_sent(res) == ["Svc.service.kick", "Svc.service.restart"]
    # The first planner would retry the useless one until max_steps.
    res = _run(c, {"Svc.service.kick": _noop, "Svc.service.restart": _sets_up}, planner=FirstPlanner())
    assert res.status == "failed" and set(_mutations_sent(res)) == {"Svc.service.kick"}


def test_goal_directed_prefers_no_approval_when_otherwise_equal():
    gated = _mutation("service.restart", SERVICE_STATUS)
    free = _mutation("service.start", SERVICE_STATUS)
    c = _contract([gated, free], ["require approval for Svc.service.restart", "allow Svc.service.start"])
    res = _run(c, {"Svc.service.restart": _sets_up, "Svc.service.start": _sets_up}, planner=GoalDirectedPlanner())
    assert res.status == "satisfied"
    assert _mutations_sent(res) == ["Svc.service.start"]
    # The first planner asks a human for the gated one.
    res = _run(c, {"Svc.service.restart": _sets_up, "Svc.service.start": _sets_up}, run_store=MemoryRunStore(), planner=FirstPlanner())
    assert res.status == "waiting_for_approval"


# --------------------------------------------------- external (model) planners


def test_external_planner_never_sees_a_denied_utility():
    seen = []

    def choose(view):
        seen.append([(c.utility.id, c.authority) for c in view.menu])
        return view.menu[0].utility.id

    c = _contract(
        [_mutation("service.purge"), _mutation("service.start")], ["deny Svc.service.purge", "allow Svc.service.start"]
    )
    res = _run(
        c, {"Svc.service.purge": _sets_up, "Svc.service.start": _sets_up}, planner=CallablePlanner(choose, name="model")
    )
    assert res.status == "satisfied"
    assert seen == [[("Svc.service.start", AUTHORITY_ALLOW)]]


def test_off_menu_proposal_fails_closed_before_any_call():
    c = _contract(
        [_mutation("service.purge"), _mutation("service.start")], ["deny Svc.service.purge", "allow Svc.service.start"]
    )
    res = _run(
        c,
        {"Svc.service.purge": _sets_up, "Svc.service.start": _sets_up},
        planner=CallablePlanner(lambda view: "Svc.service.purge", name="model"),
    )
    assert res.status == "failed"
    assert "not a permitted action" in res.failure
    assert _mutations_sent(res) == []
    assert res.plan[0]["choice"] == "Svc.service.purge"  # what it tried is on the record


def test_planner_that_declines_fails_without_acting():
    c = _contract([_mutation("service.start")], ["allow Svc.service.start"])
    res = _run(c, {"Svc.service.start": _sets_up}, planner=CallablePlanner(lambda view: None))
    assert res.status == "failed" and _mutations_sent(res) == []


def test_plan_records_are_digest_bound_and_reproducible():
    c = _contract([_mutation("cache.flush", CACHE), _mutation("service.restart", SERVICE_STATUS)], ["allow Svc.*"])
    ex = {"Svc.cache.flush": _noop, "Svc.service.restart": _sets_up}
    one = _run(c, ex, planner=GoalDirectedPlanner()).plan
    two = _run(c, ex, planner=GoalDirectedPlanner()).plan
    assert one == two
    rec = one[0]
    assert rec["digest"].startswith("sha256:")
    assert rec["unmet_goals"] == ["up"]
    assert {m["utility"]: m["relevance"] for m in rec["menu"]} == {"Svc.cache.flush": 0, "Svc.service.restart": 2}


def test_plan_survives_approval_resume():
    from gluless.models import Approval, ApprovalDecision

    c = _contract([_mutation("service.restart", SERVICE_STATUS)], ["require approval for Svc.service.restart"])
    store = MemoryRunStore()
    ex = {"Svc.service.restart": _sets_up}
    rt = GluLessRuntime(c, run_id="r", planner=GoalDirectedPlanner())
    stopped = rt.execute_contract({"service": {"status": "down"}}, server_url=ex, run_store=store)
    assert stopped.status == "waiting_for_approval" and len(stopped.plan) == 1
    p = stopped.pending_approval
    approval = Approval(
        contract=p["contract"],
        action=p["action"],
        utility=p["utility"],
        decision=ApprovalDecision.APPROVED,
        approver="h",
    )
    done = GluLessRuntime(c, run_id="r", planner=GoalDirectedPlanner()).resume(approval, store, server_url=ex)
    assert done.status == "satisfied"
    assert done.plan[0] == stopped.plan[0] and len(done.plan) == 2


def test_default_planner_is_goal_directed():
    assert GluLessRuntime(_contract([], [])).planner.name == GoalDirectedPlanner.name
