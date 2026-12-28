"""The authority surface says, before any run, exactly what the runtime will decide."""
import json
from pathlib import Path

from gluless import ir
from gluless.cli import main
from gluless.models import (
    Contract,
    EvidenceRequirement,
    Goal,
    Limit,
    SideEffectType,
    Utility,
    UtilityTransport,
    UtilityType,
)
from gluless.surface import surface

REPO = Path(__file__).resolve().parents[3]


def _u(uid, effect, utype=UtilityType.MUTATION, cost=None, method="POST"):
    ns, rest = uid.split(".", 1)
    return Utility(id=uid, name=rest, namespace=ns, description="", type=utype, side_effects=effect, cost=cost,
                   transport=UtilityTransport(type="openapi", method=method, path="/" + rest.replace(".", "/")))


def _contract(limits):
    return Contract(
        id="surface-demo",
        goals=[Goal(id="g1", expression="services.api.status == healthy")],
        limits=[Limit(id=f"l{i}", action_pattern=p) for i, p in enumerate(limits)],
        utilities=[
            _u("Svc.services.list", SideEffectType.READ, UtilityType.READ, method="GET"),
            _u("Svc.service.create", SideEffectType.CREATE, cost=2),
            _u("Svc.service.delete", SideEffectType.DELETE),
            _u("Svc.sessions.nudge", SideEffectType.EXTERNAL_MESSAGE),
            _u("Svc.cluster.scale", SideEffectType.INFRASTRUCTURE),
        ],
        evidence_requirements=[EvidenceRequirement(id="ev-ok", assertion="response.status == 200")],
    )


def test_surface_matches_the_runtime_decisions():
    c = _contract(["deny *", "allow Svc.services.list", "allow Svc.service.create",
                   "require approval for Svc.cluster.scale", "budget calls 5", "budget spend 10"])
    s = surface(c)
    by = {e.utility: e for e in s.entries}
    assert by["Svc.services.list"].decision == "allow" and by["Svc.services.list"].limit_id == "l1"
    assert by["Svc.service.create"].decision == "allow" and by["Svc.service.create"].cost == 2
    assert by["Svc.service.delete"].decision == "deny" and by["Svc.service.delete"].limit_id == "l0"
    assert by["Svc.cluster.scale"].decision == "approval_required"
    assert by["Svc.sessions.nudge"].decision == "deny"
    assert s.budgets == {"calls": 5, "spend": 10}
    assert [e.utility for e in s.autonomous_mutations] == ["Svc.service.create"]
    assert s.worst_autonomous_effect == "create"
    assert s.valid and s.evidence_required == ["ev-ok"]
    assert s.contract_ref == ir.contract_id_ref(c)


def test_secure_default_is_visible_as_default_not_as_a_limit():
    s = surface(_contract([]))
    by = {e.utility: e for e in s.entries}
    assert by["Svc.services.list"].decision == "allow" and by["Svc.services.list"].by_default
    assert by["Svc.cluster.scale"].decision == "deny" and by["Svc.cluster.scale"].by_default
    assert s.autonomous_mutations == []
    assert s.worst_autonomous_effect is None


def test_wildcard_allow_exposes_the_worst_effect():
    s = surface(_contract(["allow *"]))
    assert s.worst_autonomous_effect == "infrastructure"
    assert len(s.autonomous_mutations) == 4
    text = "\n".join(s.lines())
    assert "AUTONOMOUS_MUTATIONS=4 worst_effect=infrastructure" in text
    assert "BUDGET none" in text


def test_report_is_deterministic_and_sorted():
    c = _contract(["deny *", "allow Svc.service.create", "allow Svc.services.list"])
    a, b = surface(c).lines(), surface(c).lines()
    assert a == b
    allow_block = a[a.index("ALLOW (2)") + 1: a.index("APPROVAL (0)")]
    assert [line.split()[0] for line in allow_block] == ["read", "create"]  # effect order, least consequential first


def test_invalid_contract_is_reported_not_hidden():
    c = _contract(["deny *", "allow Svc.nothing.here"])
    s = surface(c)
    assert not s.valid
    assert any("selector" in v or "unmatched" in v for v in s.violations), s.violations
    assert "CONTRACT_VALID=FAIL" in s.lines()


def test_cli_surface_on_ir_json(tmp_path, capsys):
    c = _contract(["deny *", "allow Svc.services.list", "require approval for Svc.service.create"])
    p = tmp_path / "c.json"
    p.write_text(ir.dump_contract(c), encoding="utf-8")
    assert main(["surface", "--contract", str(p)]) == 0
    out = capsys.readouterr().out
    assert "SURFACE utilities=5 allow=1 approval=1 deny=3" in out
    assert "APPROVAL (1)" in out and "Svc.service.create" in out
    assert main(["surface", "--contract", str(p), "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["summary"]["approval_required"] == 1 and doc["contract_ref"].startswith("surface-demo@sha256:")


def test_cli_surface_on_glu_with_openapi(capsys):
    glu = REPO / "pack" / "assets" / "contracts" / "services-healthy.glu"
    spec = REPO / "api" / "openapi.yaml"
    code = main(["surface", "--contract", str(glu), "--openapi", str(spec)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "CONTRACT_VALID=PASS" in out and "Monitoring.services.list" in out


def test_goal_whitespace_is_rendered_verbatim():
    c = _contract(["allow *"]).model_copy(update={"goals": [Goal(id="g", expression='name == "a  b"\nexists foo')]})
    text = surface(c).lines()
    assert 'GOAL name == "a  b"\\nexists foo' in text
