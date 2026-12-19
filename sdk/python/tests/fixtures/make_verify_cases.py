"""Regenerate conformance/v0.1/verify/*.json: offline-verification cases.

Each case is a contract, a run record the Python runtime produced (some then
edited or re-sealed the way a forger would), and the verdict every runtime's
Verify must reach. The Go harness re-derives every digest in these records, so
the cases also pin byte parity of the evidence, action and approval digests
across runtimes. Run:

    python tests/fixtures/make_verify_cases.py
"""

import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from test_verify import _contract, _reseal, _run  # noqa: E402

from gluless import ir  # noqa: E402
from gluless.verify import verify  # noqa: E402

OUT = HERE.parents[3] / "conformance" / "v0.1" / "verify"


def _cases():
    allow = _contract(["allow *"])
    gated = _contract(["allow read", "require approval for Ops.deploy.start"])
    policy = _contract(["allow *", "budget calls 3"], requirements=["response.status == 200"])
    strict = _contract(["allow read", "deny Ops.deploy.start"])
    unicode_contract = _contract(["allow *"], goals=('deploy.status == "dóne ✓"',))

    yield "satisfied-run-verifies", "A satisfied run's own record verifies.", allow, _run(allow)
    yield "approved-run-verifies", "The approval binds to the re-derived action digest.", gated, _run(gated, approve=True)
    yield "policy-and-budget-verify", "Evidence policy re-judged; calls re-counted.", policy, _run(policy)
    yield "unicode-goal-verifies", "Canonical form keeps non-ASCII and quotes byte-identical.", unicode_contract, _run(unicode_contract, done="dóne ✓")

    r = _run(gated, approve=True)
    r["approvals"] = []
    yield "approval-removed-is-unauthorized", "An approval-gated mutation with no Approval.", gated, r

    r = _run(gated, approve=True)
    a = r["approvals"][0]
    a["action"] = "sha256:" + "0" * 64
    a["digest"] = ir.digest({k: v for k, v in a.items() if k != "digest"})
    yield "approval-for-other-action-is-unauthorized", "A resealed Approval naming another action.", gated, r

    r = _run(allow)
    r["evidence"][-2]["claim"]["deploy"]["status"] = "forged"
    yield "edited-claim-breaks-digest", "One claim value edited after the run.", allow, r

    yield "other-contract-fails-digest", "The record names a different contract.", _contract(["allow *", "deny delete"]), _run(allow)

    r = _run(allow)
    r["evidence"][-2]["claim"]["deploy"]["status"] = "failed"
    yield "resealed-forgery-fails-goals", "Every digest recomputes; the observation misses the goal.", allow, _reseal(r, allow)

    yield "resealed-under-deny-is-unauthorized", "Resealed under a contract that denies the mutation.", strict, _reseal(_run(allow), strict)

    r = _run(allow)
    ev = r["evidence"]
    check = ev[-1]
    check["claim"]["observation"] = ev[0]["digest"]
    check["claim"]["response"]["evidence"] = ev[0]["digest"]
    r["evidence"] = [ev[0], ev[1], check]
    yield "judged-before-last-mutation-fails", "The check names the pre-mutation observation.", allow, _reseal(r, allow)

    r = _run(policy)
    r["evidence"][-1]["claim"]["response"]["status"] = 500
    yield "evidence-policy-rejudged", "A resealed response fact fails the assertion.", policy, _reseal(r, policy)

    # Shape parity: Python and Go accept exactly the same records.
    def approval_variant(edit):
        """Edit the approval in the ledger and in the record, then re-seal."""
        r = _run(gated, approve=True)
        for a in [r["approvals"][0]] + [e["claim"] for e in r["evidence"] if e["kind"] == "approval"]:
            edit(a)
            a["digest"] = ir.digest({k: v for k, v in a.items() if k != "digest"})
        return _reseal(r, gated)

    yield ("approval-missing-fields-is-not-an-approval", "Approval without reason and ir_version, digest resealed.",
           gated, approval_variant(lambda a: [a.pop("reason"), a.pop("ir_version")]))
    yield ("approval-extra-key-is-not-an-approval", "Approval with an undeclared key, digest resealed.",
           gated, approval_variant(lambda a: a.__setitem__("note", "x")))
    yield ("approval-empty-approver-is-well-formed", "An empty approver string is still a string.",
           gated, approval_variant(lambda a: a.__setitem__("approver", "")))

    r = _run(policy)
    r["evidence"][-1]["claim"]["requirements"][0]["passed"] = 1
    yield "requirement-passed-int-is-not-true", "Recorded passed: 1 where the runtime writes true.", policy, _reseal(r, policy)

    r = _run(allow)
    r["evidence"][0]["provenance"]["extra"] = 7
    yield "provenance-non-string-is-malformed", "A provenance value that is not a string.", allow, r

    r = _run(allow)
    r["evidence"][0]["claim"]["deploy"] = {"size": "__HUGE__"}
    yield "non-finite-number-is-malformed", "A claim number beyond float range (1e400).", allow, r

    r = _run(allow)
    r["evidence"][1] = "not evidence"
    yield "evidence-item-not-object-fails-closed", "An evidence item that is a string.", allow, r

    r = _run(allow)
    r["evidence"][-1]["claim"]["response"] = "x"
    yield "response-not-object-fails-closed", "evidence_check response facts that are a string.", allow, _reseal(r, allow)

    r = _run(gated, approve=True)
    r["approvals"] = ["x"]
    yield "approval-not-object-fails-closed", "An approval that is a string.", gated, r

    read_gated = _contract(["require approval for read", "allow Ops.deploy.start"])
    ref = ir.contract_id_ref(read_gated)

    def read_approval(action):
        a = {"contract": ref, "action": action, "utility": "Ops.deploy.get", "decision": "approved",
             "approver": "conformance", "reason": None, "ir_version": "0.1.0"}
        return {**a, "digest": ir.digest(a)}

    def with_read_approvals(action_for):
        """Each gated read preceded, in the ledger, by the Approval for it."""
        r = _reseal(_run(allow), read_gated)
        evidence, approvals = [], []
        for e in r["evidence"]:
            if e["kind"] == "state_observation":
                a = read_approval(action_for(e["source"]["action"]))
                approvals.append(a)
                evidence.append({"kind": "approval", "claim": a, "source": {"utility": "Ops.deploy.get"},
                                 "provenance": dict(e["provenance"]), "observed_at": e["observed_at"],
                                 "id": "", "digest": ""})
            evidence.append(e)
        r["evidence"], r["approvals"] = evidence, approvals
        return _reseal(r, read_gated)

    yield ("observation-approval-bound-to-action-verifies", "Each gated read carries its own Approval.", read_gated,
           with_read_approvals(lambda action: action))
    yield ("observation-approval-for-other-action-is-unauthorized", "Approvals naming the utility but another action.",
           read_gated, with_read_approvals(lambda action: "sha256:" + "1" * 64))

    r = _run(gated, approve=True)
    r["approvals"].append(copy.deepcopy(r["approvals"][0]))
    yield "approval-outside-ledger-is-unauthorized", "An approval added to the record but not to the ledger.", gated, r

    r = _run(allow)
    r["evidence"] = [e for e in r["evidence"] if e["kind"] != "mutation_action"]
    yield "dropped-evidence-breaks-ledger", "The mutation's evidence removed; goals still hold.", allow, r

    r = _run(allow)
    pinned = r["ledger_head"]
    r["evidence"] = [e for e in r["evidence"] if e["kind"] != "mutation_action"]
    yield ("resealed-rewrite-fails-pinned-head", "Chain re-sealed after a drop; the head published at run end pins it.",
           allow, _reseal(r, allow), pinned)

    # The same forgery with no pin VERIFIES: unpinned verification is weaker, by design.
    r = _run(allow)
    r["evidence"] = [e for e in r["evidence"] if e["kind"] != "mutation_action"]
    yield ("resealed-rewrite-unpinned-verifies", "The same re-sealed drop with no head: unpinned verify cannot see it.",
           allow, _reseal(r, allow))

    r = _run(gated, approve=True)
    yield "resumed-run-matches-pinned-head", "One chain across the approval wait.", gated, r, r["ledger_head"]

    r = _run(gated, approve=True)
    pinned = r["ledger_head"]
    a = next(e["claim"] for e in r["evidence"] if e["kind"] == "approval")
    a["approver"] = "someone-else"
    a["digest"] = ir.digest({k: v for k, v in a.items() if k != "digest"})
    r["approvals"] = [copy.deepcopy(a)]
    yield ("resealed-approval-swap-fails-pinned-head", "An approval rewritten and the chain re-sealed.",
           gated, _reseal(r, gated), pinned)

    # Evidence format gate: a record without the format marker (written before
    # format 2) is refused, never misread, even when every digest recomputes.
    r = _run(allow)
    for ev in r["evidence"]:
        del ev["provenance"]["evidence_format"]
    yield "unversioned-evidence-fails-evidence", "Every item lacks evidence_format; digests resealed.", allow, _reseal(r, allow)
    r = _run(allow)
    for ev in r["evidence"]:
        ev["provenance"]["evidence_format"] = "2"
    yield "format-2-evidence-fails-evidence", "Every item claims the pre-ledger format 2; digests resealed.", allow, _reseal(r, allow)

    # Integers compare exactly, as Python's json.loads holds them: never via float64.
    big = 9007199254740993  # 2**53 + 1: float64 would round it to 2**53
    above = _contract(["allow *"], goals=(f"deploy.status > {big - 1}",))
    yield "integer-above-2-53-goal-verifies", "2**53+1 > 2**53 holds exactly.", above, _run(above, done=big)
    equal = _contract(["allow *"], goals=(f"deploy.status == {big - 1}",))
    r = _run(equal, done=big - 1)
    r["evidence"][-2]["claim"]["deploy"]["status"] = big
    yield "integer-above-2-53-goal-is-exact", "2**53+1 resealed where the goal wants 2**53.", equal, _reseal(r, equal)

    # Reserved source keys: a source holds utility + the invocation keys, nothing else.
    r = _run(allow)
    r["evidence"][0]["source"]["server"] = "https://elsewhere.example"
    yield "source-extra-key-fails-evidence", "An observation source with an undeclared key, resealed.", allow, _reseal(r, allow)

    # Spend is summed exactly: three calls of 2**62 pass no int64 ceiling.
    def costed(limits):
        c = _contract(limits)
        return c.model_copy(update={"utilities": [u.model_copy(update={"cost": 2**62}) for u in c.utilities]})
    capped = costed(["allow *", "budget spend 9223372036854775807"])
    yield "spend-beyond-int64-fails-budget", "Three calls of 2**62 against an int64-max spend ceiling.", capped, \
        _reseal(_run(costed(["allow *"])), capped)

    r = _run(allow)
    r["status"] = "blocked"
    yield "unsatisfied-never-verifies", "Integrity holds; the run did not finish.", allow, r


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    for name, description, contract, record, *pin in _cases():
        head = pin[0] if pin else None
        case = {
            "name": name,
            "description": description,
            "contract": contract.model_dump(mode="json"),
            "record": copy.deepcopy(record),
            "expect": {"verified": None, "failed": None},
        }
        if head is not None:
            case["head"] = head
        # Raw JSON a Python dict cannot hold: a number literal beyond float range.
        text = json.dumps(case, indent=2, sort_keys=True, ensure_ascii=False).replace('"__HUGE__"', "1e400")
        report = verify(contract, json.loads(text)["record"], head=head)
        text = text.replace('"verified": null', f'"verified": {json.dumps(report.verified)}').replace(
            '"failed": null', f'"failed": {json.dumps(report.failed)}')
        (OUT / f"{name}.json").write_text(text + "\n", encoding="utf-8")
        print(name, report.verified, report.failed)


if __name__ == "__main__":
    main()
