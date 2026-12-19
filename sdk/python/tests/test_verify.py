"""`gluless verify`: a run's verdict re-derived offline from its record.

The record alone is not trusted: digests are recomputed in the IR canonical
form, authority is re-decided by the Limit evaluator, goals and evidence
assertions are re-judged on the recorded observation. No socket is opened.
"""

import copy
import json
import socket
from pathlib import Path

import pytest

from gluless import ir
from gluless.cli import EX_CONFIG, main
from gluless.evidence import EVIDENCE_FORMAT, EvidenceBuilder, evidence_digest, evidence_id
from gluless.models import Approval, ApprovalDecision, Contract
from gluless.runstore import MemoryRunStore
from gluless.runtime import GluLessRuntime
from gluless.verify import verify

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "pack" / "assets" / "contracts" / "services-healthy.glu"
OPENAPI = REPO_ROOT / "api" / "openapi.yaml"


def _contract(limits, goals=("deploy.status == done",), requirements=()):
    return Contract.model_validate(
        {
            "id": "c.verify",
            "goals": [{"id": f"g{i}", "expression": e} for i, e in enumerate(goals)],
            "limits": [{"id": f"l{i}", "action_pattern": p} for i, p in enumerate(limits)],
            "utilities": [
                {"id": "Ops.deploy.get", "name": "deploy.get", "namespace": "Ops", "description": "read", "type": "read", "side_effects": "read",
                 "transport": {"type": "openapi", "method": "GET", "path": "/deploy"}},
                {"id": "Ops.deploy.start", "name": "deploy.start", "namespace": "Ops", "description": "start", "type": "mutation",
                 "side_effects": "update", "transport": {"type": "openapi", "method": "POST", "path": "/deploy"}},
            ],
            "evidence_requirements": [{"id": f"e{i}", "assertion": a} for i, a in enumerate(requirements)],
        }
    )


def _run(contract, approve=False, done="done"):
    """In-process executors: observe -> mutate -> re-observe, persisted."""
    store = MemoryRunStore()
    executors = {
        "Ops.deploy.get": lambda world: world,
        "Ops.deploy.start": lambda world: {"deploy": {"status": done}},
    }
    rt = GluLessRuntime(contract, run_id="r1")
    result = rt.execute_contract({}, server_url=executors, utility_inputs={"Ops.deploy.start": {"ref": "v1"}},
                                 run_store=store)
    if approve:
        approval = Approval(contract=result.pending_approval["contract"], action=result.pending_approval["action"],
                            utility="Ops.deploy.start", decision=ApprovalDecision.APPROVED, approver="test")
        result = GluLessRuntime(contract, run_id="r1").resume(
            approval, store, server_url=executors, utility_inputs={"Ops.deploy.start": {"ref": "v1"}})
    assert result.status == "satisfied", result.failure
    return store.load("r1")


def _reseal(record, contract):
    """What a forger with no key but full knowledge can do: recompute every digest."""
    ref = ir.contract_id_ref(contract)
    old_to_new = {}
    for ev in record["evidence"]:
        claim = ev["claim"]
        if ev["kind"] == "evidence_check":
            claim["observation"] = old_to_new.get(claim["observation"], claim["observation"])
            if isinstance(claim["response"], dict):
                claim["response"]["evidence"] = claim["observation"]
        if "action" in ev["source"]:
            kind = {"state_observation": "observation", "mutation_action": "mutation"}[ev["kind"]]
            ev["source"]["action"] = ir.digest({"contract": ref, "run": record["run_id"], "step": ev["source"]["step"],
                                                "kind": kind, "utility": ev["source"]["utility"],
                                                "inputs": ev["source"]["inputs"]})
        ev["provenance"]["contract_ref"] = ref
        new = evidence_digest(ev["kind"], claim, ev["source"], ev["provenance"])
        old_to_new[ev["digest"]] = new
        ev["digest"], ev["id"] = new, "evidence:" + new.split(":", 1)[1][:16]
    for p in record.get("plan") or []:
        body = {k: v for k, v in p.items() if k != "digest"}
        p["digest"] = ir.digest({"contract": ref, "run": record["run_id"], **body})
    record["contract_ref"] = ref
    return record


def test_satisfied_run_verifies():
    contract = _contract(["allow *"])
    report = verify(contract, _run(contract))
    assert report.verified, report.lines()
    assert report.lines()[-1] == "VERIFIED=YES"


def test_approved_run_verifies_and_needs_its_approval():
    contract = _contract(["allow read", "require approval for Ops.deploy.start"])
    record = _run(contract, approve=True)
    assert verify(contract, record).verified
    stripped = copy.deepcopy(record)
    stripped["approvals"] = []
    assert "AUTHORITY" in verify(contract, stripped).failed


def test_approval_for_another_action_does_not_authorize():
    contract = _contract(["allow read", "require approval for Ops.deploy.start"])
    record = _run(contract, approve=True)
    a = record["approvals"][0]
    a["action"] = "sha256:" + "0" * 64
    a["digest"] = ir.digest({k: v for k, v in a.items() if k != "digest"})
    assert "AUTHORITY" in verify(contract, record).failed


def test_edited_claim_breaks_its_digest():
    contract = _contract(["allow *"])
    record = _run(contract)
    record["evidence"][-2]["claim"]["deploy"]["status"] = "forged"
    assert "EVIDENCE" in verify(contract, record).failed


def test_record_for_another_contract_fails_digest():
    record = _run(_contract(["allow *"]))
    other = _contract(["allow *", "deny delete"])
    assert "CONTRACT_DIGEST" in verify(other, record).failed


def test_resealed_forgery_is_judged_on_its_content():
    """Every digest recomputes, but the observation does not meet the goal."""
    contract = _contract(["allow *"])
    record = _run(contract)
    record["evidence"][-2]["claim"]["deploy"]["status"] = "failed"
    report = verify(contract, _reseal(record, contract))
    assert "EVIDENCE" not in report.failed and "COMPLETION" not in report.failed
    assert report.failed == ["GOALS"]


def test_resealed_mutation_under_deny_is_unauthorized():
    """Re-signing a record under a stricter contract cannot make its mutation lawful."""
    record = _run(_contract(["allow *"]))
    strict = _contract(["allow read", "deny Ops.deploy.start"])
    report = verify(strict, _reseal(record, strict))
    assert report.failed == ["AUTHORITY"]


def test_goals_judged_before_last_mutation_fail_completion():
    contract = _contract(["allow *"])
    record = _run(contract)
    ev = record["evidence"]
    # Drop the re-observation and point the check at the pre-mutation observation.
    check = ev[-1]
    check["claim"]["observation"] = ev[0]["digest"]
    check["claim"]["response"]["evidence"] = ev[0]["digest"]
    record["evidence"] = [ev[0], ev[1], check]
    report = verify(contract, _reseal(record, contract))
    assert "COMPLETION" in report.failed and not report.verified


def test_evidence_policy_rejudged_offline():
    contract = _contract(["allow *"], requirements=["response.status == 200"])
    record = _run(contract)
    assert verify(contract, record).verified
    record["evidence"][-1]["claim"]["response"]["status"] = 500
    assert "EVIDENCE_POLICY" in verify(contract, _reseal(record, contract)).failed


def test_unsatisfied_record_never_verifies():
    contract = _contract(["allow *"])
    record = _run(contract)
    record["status"] = "blocked"
    assert verify(contract, record).failed == ["STATUS"]


def test_not_a_record():
    assert verify(_contract(["allow *"]), {"hello": 1}).failed == ["RECORD"]
    assert verify(_contract(["allow *"]), ["not", "a", "record"]).failed == ["RECORD"]


@pytest.mark.parametrize("mangle", [
    lambda r: r["evidence"].__setitem__(0, "x"),
    lambda r: r["evidence"][0].__setitem__("provenance", []),
    lambda r: r["evidence"][-1]["claim"].__setitem__("response", "x"),
    lambda r: r.__setitem__("approvals", ["x"]),
    lambda r: r.__setitem__("plan", "x"),
    lambda r: r["evidence"][0]["source"].__setitem__("utility", ["x"]),
])
def test_hostile_record_fails_closed_without_raising(mangle):
    contract = _contract(["allow *"])
    record = _run(contract)
    mangle(record)
    report = verify(contract, record)
    assert not report.verified and report.lines()[-1] == "VERIFIED=NO"


def test_observation_approval_binds_to_its_action():
    """A read under approval needs an Approval for that exact observation, not just its utility."""
    record = _run(_contract(["allow *"]))
    gated = _contract(["require approval for read", "allow Ops.deploy.start"])
    record = _reseal(record, gated)
    ref = ir.contract_id_ref(gated)

    def approval(action):
        a = {"contract": ref, "action": action, "utility": "Ops.deploy.get", "decision": "approved",
             "approver": "t", "reason": None, "ir_version": "0.1.0"}
        return {**a, "digest": ir.digest(a)}

    observed = [e["source"]["action"] for e in record["evidence"] if e["kind"] == "state_observation"]
    record["approvals"] = [approval(a) for a in observed]
    assert verify(gated, record).verified
    record["approvals"] = [approval("sha256:" + "1" * 64) for _ in observed]
    assert verify(gated, record).failed == ["AUTHORITY"]


# --- CLI: prove --record, then verify with the network gone -----------------


def test_cli_prove_record_then_verify_offline(tmp_path, capsys, monkeypatch):
    rec_dir = tmp_path / "runs"
    code = main(["prove", "--contract", str(CONTRACT), "--openapi", str(OPENAPI), "--mock", "--record", str(rec_dir)])
    out = capsys.readouterr().out
    assert code == 0, out
    record = next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith("RECORD="))
    contract_ir = next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith("CONTRACT_IR="))

    def no_network(*a, **k):
        raise AssertionError("verify opened a socket")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    assert main(["verify", "--contract", contract_ir, "--record", record]) == 0
    out = capsys.readouterr().out
    assert "VERIFIED=YES" in out and "CONTRACT_DIGEST=PASS" in out

    # The .glu plus a local OpenAPI binds to the same contract digest.
    assert main(["verify", "--contract", str(CONTRACT), "--openapi", str(OPENAPI), "--record", record]) == 0
    capsys.readouterr()

    tampered = json.loads(Path(record).read_text())
    tampered["evidence"][0]["claim"]["services"][0]["status"] = "down"
    bad = tmp_path / "tampered.json"
    bad.write_text(json.dumps(tampered))
    assert main(["verify", "--contract", contract_ir, "--record", str(bad)]) == 1
    out = capsys.readouterr().out
    assert "EVIDENCE=FAIL" in out and "VERIFIED=NO" in out


def test_cli_verify_refuses_remote_openapi(tmp_path, capsys):
    rec = tmp_path / "r.json"
    rec.write_text("{}")
    code = main(["verify", "--contract", str(CONTRACT), "--openapi", "https://example.invalid/openapi.json",
                 "--record", str(rec)])
    assert code == EX_CONFIG


@pytest.mark.parametrize("missing", ["contract", "record"])
def test_cli_verify_missing_file(tmp_path, missing):
    present = tmp_path / "x.json"
    present.write_text("{}")
    args = {"contract": str(present), "record": str(present)}
    args[missing] = str(tmp_path / "nope.json")
    assert main(["verify", "--contract", args["contract"], "--record", args["record"]]) == EX_CONFIG


def test_every_evidence_item_carries_the_format():
    record = _run(_contract(["allow *"]))
    assert {ev["provenance"]["evidence_format"] for ev in record["evidence"]} == {EVIDENCE_FORMAT}


def test_unversioned_evidence_is_refused_even_when_resealed():
    contract = _contract(["allow *"])
    record = _run(contract)
    for ev in record["evidence"]:
        del ev["provenance"]["evidence_format"]
    report = verify(contract, _reseal(record, contract))
    assert report.failed == ["EVIDENCE"], report.lines()



@pytest.mark.parametrize("digest", ["0" * 64, "sha256:" + "A" * 64, "sha256:" + "0" * 63, "md5:" + "0" * 64, None])
def test_evidence_id_refuses_a_digest_without_the_sha256_shape(digest):
    with pytest.raises(ValueError, match="not a sha256 digest"):
        evidence_id(digest)


def test_evidence_id_takes_sixteen_hex_digits():
    assert evidence_id("sha256:" + "ab" * 32) == "evidence:" + "ab" * 8


@pytest.mark.parametrize("key", ["utility", "server", "kind"])
def test_invocation_cannot_overwrite_or_extend_the_source(key):
    with pytest.raises(ValueError, match="reserved or unknown"):
        EvidenceBuilder.build("state_observation", {}, "Ops.deploy.get", "r1", "c", invocation={"step": 0, key: "x"})


def test_source_with_an_undeclared_key_is_refused_even_when_resealed():
    contract = _contract(["allow *"])
    record = _run(contract)
    record["evidence"][0]["source"]["server"] = "https://elsewhere.example"
    assert verify(contract, _reseal(record, contract)).failed == ["EVIDENCE"]


def test_budget_ceilings_are_ascii_digits_of_any_length():
    from gluless.limits import INT64_MAX, LimitEvaluator, LimitRuleError
    assert LimitEvaluator.parse_budget("budget spend " + "9" * 5000) == ("spend", INT64_MAX)
    assert LimitEvaluator.parse_budget("budget spend 0007") == ("spend", 7)
    with pytest.raises(LimitRuleError):
        LimitEvaluator.parse_budget("budget spend \u0661\u0662")
