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

    r = _run(allow)
    r["evidence"] = [e for e in r["evidence"] if e["kind"] != "mutation_action"]
    yield "dropped-evidence-breaks-ledger", "The mutation's evidence removed; goals still hold.", allow, r

    r = _run(allow)
    pinned = r["ledger_head"]
    r["evidence"] = [e for e in r["evidence"] if e["kind"] != "mutation_action"]
    yield ("resealed-rewrite-fails-pinned-head", "Chain re-sealed after a drop; the head published at run end pins it.",
           allow, _reseal(r, allow), pinned)

    r = _run(gated, approve=True)
    yield "resumed-run-matches-pinned-head", "One chain across the approval wait.", gated, r, r["ledger_head"]

    r = _run(allow)
    r["status"] = "blocked"
    yield "unsatisfied-never-verifies", "Integrity holds; the run did not finish.", allow, r


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    for name, description, contract, record, *pin in _cases():
        record = json.loads(json.dumps(copy.deepcopy(record)))
        head = pin[0] if pin else None
        report = verify(contract, record, head=head)
        case = {
            "name": name,
            "description": description,
            "contract": contract.model_dump(mode="json"),
            "record": record,
            "expect": {"verified": report.verified, "failed": report.failed},
        }
        if head is not None:
            case["head"] = head
        (OUT / f"{name}.json").write_text(json.dumps(case, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print(name, report.verified, report.failed)


if __name__ == "__main__":
    main()
