"""Authority diff: the Contract Decision Record between two contracts."""
import json

from gluless import ir
from gluless.cli import main
from gluless.diff import diff
from gluless.models import Contract


def _c(limits, utilities=None, goal="services.api.status == healthy", evidence=None):
    utilities = utilities or ["read", "restart", "delete"]
    kinds = {"read": ("read", "read", "GET", "/s"), "restart": ("mutation", "update", "POST", "/s/restart"),
             "delete": ("mutation", "delete", "DELETE", "/s"), "scale": ("mutation", "infrastructure", "POST", "/cluster")}
    doc = {"id": "d", "goals": [{"id": "g", "expression": goal}],
           "limits": [{"id": f"l{i}", "action_pattern": a} for i, a in enumerate(limits)],
           "utilities": [{"id": f"Svc.{n}", "name": n, "namespace": "Svc", "description": "", "type": kinds[n][0],
                          "side_effects": kinds[n][1], "transport": {"type": "openapi", "method": kinds[n][2], "path": kinds[n][3]}}
                         for n in utilities]}
    if evidence:
        doc["evidence_requirements"] = [{"id": e, "assertion": goal} for e in evidence]
        doc["evidence_policy"] = {"required": list(evidence)}
    return Contract.model_validate(doc)


def test_identical_contracts_do_not_change():
    a = _c(["deny *", "allow read"])
    d = diff(a, a)
    assert not d.changed and d.lines()[4] == "CHANGED=NO" and d.widening == []


def test_opening_a_mutation_widens_and_is_listed_first():
    before = _c(["deny *", "allow read"])
    after = _c(["deny *", "allow read", "allow Svc.delete", "require approval for Svc.restart"])
    d = diff(before, after)
    assert [c.utility for c in d.widening] == ["Svc.delete", "Svc.restart"]
    lines = d.lines()
    assert lines[5] == "WIDENING=2"
    assert lines[6].startswith("WIDENS CHANGED  Svc.delete") and "decision deny->allow" in lines[6]
    assert lines[7].startswith("WIDENS CHANGED  Svc.restart") and "decision deny->approval_required" in lines[7]


def test_narrowing_renames_and_defaults_are_not_widening():
    before = _c(["allow *"])
    after = _c(["allow *", "deny Svc.delete"])
    d = diff(before, after)
    assert d.changed and d.widening == [] and d.utilities[0].fields == ["decision", "limit_id"]
    renamed = Contract.model_validate({**json.loads(ir.dump_contract(before)), "limits": [{"id": "renamed", "action_pattern": "allow *"}]})
    d2 = diff(before, renamed)
    assert d2.before_ref != d2.after_ref  # the digest moved
    assert [c.fields for c in d2.utilities] == [["limit_id"]] * 3 and not d2.widening


def test_added_removed_budgets_goals_evidence():
    before = _c(["deny *", "allow read", "budget calls 5"], utilities=["read", "restart"])
    after = _c(["deny *", "allow read", "allow Svc.scale", "budget calls 9", "budget spend 3"],
               utilities=["read", "scale"], goal="services.api.status == degraded", evidence=["e1"])
    d = diff(before, after)
    kinds = {c.utility: c.kind for c in d.utilities}
    assert kinds == {"Svc.restart": "removed", "Svc.scale": "added"}
    assert d.budgets == {"calls": [5, 9], "spend": [None, 3]}
    text = "\n".join(d.lines())
    assert "WIDENS ADDED    Svc.scale" in text and "REMOVED  Svc.restart" in text
    assert "BUDGET   calls 5->9" in text and "BUDGET   spend none->3" in text
    assert "GOAL-    services.api.status == healthy" in text and "GOAL+    services.api.status == degraded" in text
    assert "EVIDENCE+ e1" in text


def test_cli_gate_exit_codes(tmp_path, capsys):
    b, a = tmp_path / "b.json", tmp_path / "a.json"
    b.write_text(ir.dump_contract(_c(["deny *", "allow read"])))
    a.write_text(ir.dump_contract(_c(["deny *", "allow read", "allow Svc.delete"])))
    assert main(["diff", "--before", str(b), "--after", str(a)]) == 0
    assert "WIDENING=1" in capsys.readouterr().out
    assert main(["diff", "--before", str(b), "--after", str(a), "--fail-on-widening"]) == 2
    assert main(["diff", "--before", str(a), "--after", str(b), "--fail-on-widening"]) == 0
    capsys.readouterr()
    assert main(["diff", "--before", str(b), "--after", str(a), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["widening"] == 1
