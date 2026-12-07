"""The goal language: exists, all, numeric comparison, no coercion (plan Phase 1)."""

import pytest

from gluless import goals
from gluless.models import Contract, EvidencePolicy, EvidenceRequirement, Goal, Limit
from gluless.runtime import GluLessRuntime
from gluless.validate import validate

STATE = {
    "services": {
        "healthy": True,
        "count": 2,
        "ratio": 0.5,
        "items": [{"status": "healthy", "instances": 3}, {"status": "healthy", "instances": 1}],
        "none": [],
        "label": "200",
    },
    "auth-service": {"version": "v1.2.0", "owner": None},
}


@pytest.mark.parametrize(
    "expr,expected",
    [
        ("services.healthy == true", True),
        ("services.count == 2", True),
        ("services.count >= 2", True),
        ("services.count > 2", False),
        ("services.ratio < 1", True),
        ("services.ratio <= 0.5", True),
        ("exists services.items", True),
        ("exists services.missing", False),
        ("exists auth-service.owner", True),  # present, value null
        ("auth-service.owner == null", True),
        ("services observed", True),
        ("all services.items: status == healthy", True),
        ("all services.items: instances >= 2", False),
        ("all services.none: status == healthy", False),  # empty never proves anything
        ("auth-service.version == v1.2.0", True),
        ("auth-service.version == 'v1.2.0'", True),
        ("services.count == 2 and services.healthy == true", True),
        ("services.count == 2\nservices.healthy == false", False),
    ],
)
def test_predicates(expr, expected):
    assert goals.evaluate(expr, STATE) is expected


@pytest.mark.parametrize(
    "expr",
    [
        "services.count == \"2\"",  # string literal never equals a number
        "services.label == 200",  # number literal never equals a string
        "services.healthy == 1",  # booleans are not numbers
        "services.healthy > 0",
        "services.label >= 100",  # ordering compares numbers only
        "missing.path != anything",  # an unresolved path is never true, even for !=
    ],
)
def test_no_coercion(expr):
    assert goals.evaluate(expr, STATE) is False


@pytest.mark.parametrize(
    "expr",
    ["", "services ==", "a = 1", "git.commit_exists(sha)", "all services.items", "a == 1 and", "and a == 1",
     "exists", "a == 1 or b == 2"],
)
def test_outside_the_language_is_rejected(expr):
    with pytest.raises(goals.GoalSyntaxError):
        goals.parse(expr)


def test_validator_rejects_unparseable_goal_and_evidence_before_io():
    c = Contract(
        id="c",
        goals=[Goal(id="g", expression="service is up")],
        limits=[],
        utilities=[],
        evidence_requirements=[EvidenceRequirement(id="e", assertion="it worked")],
    )
    codes = {v.code for v in validate(c)}
    assert {"goal.unparseable", "evidence.unparseable"} <= codes


def test_runtime_goal_evaluation_uses_the_language():
    assert GluLessRuntime.evaluate_goal(STATE, Goal(id="g", expression="services.count >= 2"))
    assert not GluLessRuntime.evaluate_goal(STATE, Goal(id="g", expression="not a goal"))


# ------------------------------------------------------------ evidence policy


def _read_utility():
    from gluless.models import SideEffectType, Utility, UtilityTransport, UtilityType

    return Utility(id="Svc.state.read", name="state.read", namespace="Svc", description="", type=UtilityType.READ,
                   side_effects=SideEffectType.READ,
                   transport=UtilityTransport(type="openapi", method="GET", path="/state"))


def _run(evidence, policy=None):
    c = Contract(
        id="c",
        goals=[Goal(id="g", expression="services.count >= 2")],
        limits=[Limit(id="l", action_pattern="allow Svc.state.read")],
        utilities=[_read_utility()],
        evidence_requirements=[EvidenceRequirement(id=f"e{i}", assertion=a) for i, a in enumerate(evidence)],
        evidence_policy=policy or EvidencePolicy(),
    )
    return GluLessRuntime(c).execute_contract(STATE, {"Svc.state.read": lambda s: STATE})


def test_satisfied_only_when_required_evidence_holds():
    ok = _run(["all services.items: status == healthy", "response.status == 200"])
    assert ok.status == "satisfied"
    check = [e for e in ok.evidence if e.kind == "evidence_check"][-1]
    assert [r["passed"] for r in check.claim["requirements"]] == [True, True]
    assert check.provenance["contract_ref"].startswith("c@sha256:")
    bad = _run(["services.count > 5"])
    assert bad.status == "failed" and "evidence policy is unmet" in bad.failure


def test_policy_names_what_suffices():
    res = _run(["services.count > 5", "exists services.items"], EvidencePolicy(required=["e1"]))
    assert res.status == "satisfied"
    check = [e for e in res.evidence if e.kind == "evidence_check"][-1]
    assert [r["id"] for r in check.claim["requirements"]] == ["e1"]


def test_goal_true_without_reobservation_is_not_done():
    from gluless.models import SideEffectType, Utility, UtilityTransport, UtilityType

    act = Utility(id="Svc.state.fix", name="state.fix", namespace="Svc", description="", type=UtilityType.MUTATION,
                  side_effects=SideEffectType.UPDATE,
                  transport=UtilityTransport(type="openapi", method="POST", path="/fix"))
    c = Contract(id="c", goals=[Goal(id="g", expression="fixed == true")],
                 limits=[Limit(id="l", action_pattern="allow Svc.state.fix")], utilities=[act])
    res = GluLessRuntime(c).execute_contract({}, {"Svc.state.fix": lambda s: {"fixed": True}})
    assert res.status == "failed"
    assert "not re-observed" in res.failure
