"""Offline proof checking: re-derive a run's verdict from its record alone.

`prove` says PROVEN=YES at the moment it runs. `verify` lets a different agent,
later, with no network and no trust in the process that ran, check that claim
against the exact contract it names. Every digest is re-derived from content in
the one IR canonical form (gluless.ir); every judgement is made again from the
recorded observation with the same goal language and Limit evaluator the
runtime uses. Nothing here opens a socket. Malformed input fails a check; it
never raises.

Checks, in order (each one names what it re-derives):

    RECORD            the record is a run record (RunStore snapshot or Result)
    CONTRACT_DIGEST   '<id>@sha256:<hex>' of the given contract == record's
    CONTRACT_VALID    the contract passes static validation (SACT)
    EVIDENCE          every evidence item is well formed (strings where strings
                      are due, finite numbers) and its digest/id recompute;
                      provenance names this run, contract and contract ref
    LEDGER            the evidence is one hash chain from this run's genesis:
                      each item's `prev` is the digest before it; the chain's
                      head equals the record's ledger_head and, when given,
                      the head pinned when the run ended
    AUTHORITY         every invocation the evidence shows (one per
                      state_observation / mutation_action) is a utility of the
                      contract with the matching type; its recorded action
                      digest re-derives from its step and inputs; it was `allow`
                      under the Limits, or `approval_required` with an unused,
                      approved, well-formed Approval whose digest recomputes and
                      which names this contract, this utility and that action.
                      Approvals are read from the ledger (`approval` evidence);
                      the record's `approvals` list must equal them
    BUDGET            calls and spend re-counted from the evidence stay within
                      declared ceilings; wall time as recorded
    PLAN              every planning record's digest recomputes
    COMPLETION        the run ends with an evidence_check whose observation is
                      in the record and was made after the last mutation
    GOALS             every Goal holds on that observation's claim
    EVIDENCE_POLICY   every required assertion holds on that claim + the
                      response facts, and matches what the run recorded
    STATUS            the record's status is satisfied

What remains trusted: that the observation claim is what the capability
returned. Digests make a record tamper-evident against its contract, not
signed; signing belongs to an external store. Without a pinned head, someone
who rewrites a record can re-seal the whole chain; with the head published
when the run ended (`prove` prints LEDGER_HEAD), a dropped, inserted,
reordered or re-sealed evidence item or approval is detected. Plan records and
recorded wall time are outside the chain: plans are never proof, and wall time
is self-reported.

The Go runtime's Verify applies the same rules; conformance/v0.1/verify holds
both to the same verdicts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from gluless import goals, ir, signing, validate
from gluless import goals as goal_lang
from gluless.evidence import (
    EVIDENCE_FORMAT,
    INVOCATION_KEYS,
    INVOCATION_REQUIRED_KEYS,
    evidence_digest,
    evidence_id,
    ledger_genesis,
)
from gluless.limits import EFFECT_ALLOW, EFFECT_APPROVAL, EFFECT_UNPROVEN, LimitEvaluator
from gluless.models import IR_VERSION, Contract, UtilityType

#: Evidence kinds that stand for one invocation each.
_INVOCATION_KINDS = {"state_observation": "observation", "mutation_action": "mutation"}
_APPROVAL_KEYS = {"contract", "action", "utility", "decision", "approver", "reason", "ir_version"}


# Without a pinned head, LEDGER proves only that the record is internally one
# chain: a forger who reseals every item and the record's own ledger_head passes.
_UNPINNED = "unpinned: detects edits, drops and reorders, not a whole-record reseal; pass --head"

# Every key an evidence source may hold: what the builder writes, nothing else.
_SOURCE_KEYS = INVOCATION_KEYS | {"utility"}


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class Report:
    checks: List[Check] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    @property
    def failed(self) -> List[str]:
        return [c.name for c in self.checks if not c.passed]

    def lines(self) -> List[str]:
        out = [f"{c.name}={'PASS' if c.passed else 'FAIL'}" + (f" {c.detail}" if c.detail else "") for c in self.checks]
        out.append(f"VERIFIED={'YES' if self.verified else 'NO'}")
        return out


def _d(v: Any) -> Dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _finite(v: Any) -> bool:
    """JSON values only, numbers finite (a literal such as 1e400 is not)."""
    if isinstance(v, bool) or v is None or isinstance(v, (str, int)):
        return True
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, list):
        return all(_finite(x) for x in v)
    if isinstance(v, dict):
        return all(isinstance(k, str) and _finite(x) for k, x in v.items())
    return False


def _well_formed(ev: Any) -> bool:
    if not isinstance(ev, dict):
        return False
    prov = ev.get("provenance")
    return (
        isinstance(ev.get("kind"), str)
        and isinstance(ev.get("claim"), dict)
        and isinstance(ev.get("source"), dict)
        and isinstance(prov, dict)
        and all(isinstance(v, str) for v in prov.values())
        and isinstance(ev.get("digest"), str)
        and isinstance(ev.get("id"), str)
        and _finite(ev["claim"])
        and _finite(ev["source"])
    )


def _approval_ok(a: Any) -> bool:
    """Exactly the Approval IR keys plus its digest, each of its declared type."""
    if not isinstance(a, dict) or set(a) != _APPROVAL_KEYS | {"digest"}:
        return False
    return (
        all(isinstance(a[k], str) for k in ("contract", "action", "utility", "approver", "digest"))
        and a["decision"] in ("approved", "denied")
        and (a["reason"] is None or isinstance(a["reason"], str))
        and a["ir_version"] == IR_VERSION
    )


def _budget_used(record: Dict[str, Any], dim: str) -> Any:
    """Recorded use: a RunStore snapshot keeps {calls, spend, elapsed_ms}; a
    Result keeps {dim: {limit, used}}."""
    budget = _d(record.get("budget"))
    if isinstance(budget.get(dim), dict):
        return budget[dim].get("used")
    return budget.get({"wall_time_ms": "elapsed_ms", "deadline": "last_at_ms"}.get(dim, dim))


def verify(contract: Contract, record: Any, head: Optional[str] = None, signer: Optional[str] = None) -> Report:
    """Re-derive the run's verdict. `head` pins the ledger head published when
    the run ended (empty means no pin); without it the chain is checked for
    internal consistency only."""
    report = Report()
    try:
        _verify(contract, record, report, head or None, signer or None)
    except Exception as e:  # noqa: BLE001 - a verifier fails closed, it never raises
        report.checks.append(Check("RECORD", False, f"verifier could not read the record: {e.__class__.__name__}"))
    return report


def _verify(contract: Contract, record: Any, report: Report, head: Optional[str], signer: Optional[str] = None) -> None:
    add = lambda name, ok, detail="": report.checks.append(Check(name, bool(ok), detail))  # noqa: E731

    if not isinstance(record, dict):
        add("RECORD", False, "not a run record: not a JSON object")
        return
    run = record.get("run_id") if isinstance(record.get("run_id"), str) and record.get("run_id") else record.get("run")
    raw = record.get("evidence")
    if not isinstance(run, str) or not run or not isinstance(raw, list):
        add("RECORD", False, "not a run record: needs run_id (or run), contract_ref and an evidence list")
        return
    add("RECORD", True, f"run={run} status={record.get('status')} evidence={len(raw)}")

    ref = ir.contract_id_ref(contract)
    named = record.get("contract_ref")
    add("CONTRACT_DIGEST", named == ref, f"contract={ref}" if named == ref else f"record names {named}, contract is {ref}")

    violations = validate.validate(contract)
    add("CONTRACT_VALID", not violations, "; ".join(f"{v.code}: {v.message}" for v in violations))

    # EVIDENCE: shape, integrity and binding of every item. A malformed item is
    # kept in place (so positions still count) as an empty, kindless item.
    bad: List[str] = []
    evidence: List[Dict[str, Any]] = []
    by_digest: Dict[str, int] = {}
    for i, ev in enumerate(raw):
        if not _well_formed(ev):
            bad.append(f"#{i} malformed")
            evidence.append({})
            continue
        evidence.append(ev)
        digest = evidence_digest(ev["kind"], ev["claim"], ev["source"], ev["provenance"])
        prov = ev["provenance"]
        if prov.get("evidence_format") != EVIDENCE_FORMAT:
            bad.append(f"#{i} evidence_format {prov.get('evidence_format')!r} is not {EVIDENCE_FORMAT!r}")
        elif ev["digest"] != digest:
            bad.append(f"#{i} digest {ev['digest']} != {digest}")
        elif ev["id"] != evidence_id(digest):
            bad.append(f"#{i} id {ev['id']} does not match its digest")
        source_extra = set(ev["source"]) - _SOURCE_KEYS
        tokens = ev["source"].get("tokens")
        if source_extra or not isinstance(ev["source"].get("utility"), str) or (
            "tokens" in ev["source"] and (isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0)):
            bad.append(f"#{i} source keys {sorted(ev['source'])} are not utility + {sorted(INVOCATION_REQUIRED_KEYS)} (+ tokens)")
        if prov.get("run") != run or prov.get("contract") != contract.id or prov.get("contract_ref") != ref:
            bad.append(f"#{i} provenance is not run={run} contract={ref}")
        by_digest[digest] = i
    add("EVIDENCE", not bad, "; ".join(bad) if bad else f"{len(evidence)} digests recompute")

    # LEDGER: one chain from genesis, ending where the record and the pin say.
    link = ledger_genesis(ref, run)
    broken: List[str] = []
    for i, ev in enumerate(raw):
        prov = ev.get("provenance") if isinstance(ev, dict) else None
        prev = prov.get("prev") if isinstance(prov, dict) else None
        if not isinstance(prev, str) or prev != link:
            broken.append(f"#{i} prev does not link to {'genesis' if i == 0 else f'#{i - 1}'}")
        digest = ev.get("digest") if isinstance(ev, dict) else None
        link = digest if isinstance(digest, str) else ""
    if record.get("ledger_head") is not None and record.get("ledger_head") != link:  # absent: Result-less records
        broken.append(f"record ledger_head {record.get('ledger_head')} is not the chain head {link}")
    if head is not None and head != link:
        broken.append(f"chain head {link} is not the pinned head {head}")
    add("LEDGER", not broken, "; ".join(broken) if broken else f"head={link}" + (" (pinned)" if head else f" ({_UNPINNED})"))

    # AUTHORITY: every invocation shown by the evidence was permitted.
    utilities = {u.id: u for u in contract.utilities}
    evaluator = LimitEvaluator(contract)
    approvals: List[Dict[str, Any]] = []
    problems: List[str] = []
    # Approvals come from the ledger; the record's list is only a copy of them.
    listed = [e["claim"] for e in evidence if e.get("kind") == "approval"]
    copied = record.get("approvals") if record.get("approvals") is not None else []
    if ir.canonical_json({"a": copied}) != ir.canonical_json({"a": listed}):
        problems.append("record approvals differ from the approvals in the ledger")
    for j, a in enumerate(listed):
        if not _approval_ok(a):
            problems.append(f"approval #{j} is not an Approval")
        elif ir.digest({k: v for k, v in a.items() if k != "digest"}) != a["digest"]:
            problems.append(f"approval #{j} digest does not recompute")
        elif a["contract"] == ref and a["decision"] == "approved":
            approvals.append(a)
    unused = list(approvals)
    invocations = 0
    for i, ev in enumerate(evidence):
        kind = _INVOCATION_KINDS.get(ev.get("kind"))
        if kind is None:
            continue
        invocations += 1
        source = ev["source"]
        uid = source.get("utility")
        utility = utilities.get(uid) if isinstance(uid, str) else None
        if utility is None:
            problems.append(f"#{i} {uid} is not a utility of this contract")
            continue
        if (kind == "mutation") != (utility.type == UtilityType.MUTATION):
            problems.append(f"#{i} {uid} ({utility.type.value}) recorded as {kind}")
            continue
        action = ir.digest({"contract": ref, "run": run, "step": source.get("step"), "kind": kind,
                            "utility": uid, "inputs": source.get("inputs", {})})
        if source.get("action") != action:
            problems.append(f"#{i} {uid} action digest does not recompute from its step and inputs")
            continue
        effect = evaluator.evaluate(utility).effect
        if effect == EFFECT_ALLOW:
            continue
        if effect != EFFECT_APPROVAL:
            problems.append(f"#{i} {uid} is {effect} under the Limits")
            continue
        match = next((a for a in unused if a["action"] == action and a["utility"] == uid), None)
        if match is None:
            problems.append(f"#{i} {uid} requires approval and no unused approved Approval binds to its action")
            continue
        unused.remove(match)
    add("AUTHORITY", not problems, "; ".join(problems) if problems else
        f"{invocations} invocations permitted, {len(approvals) - len(unused)} by approval")

    # UNPROVEN: markers are reported; an unproven goal can never have been satisfied
    # autonomously and an unproven utility can never have been invoked.
    unproven_goals = [g.id for g in contract.goals if goal_lang.is_unproven(g.expression)]
    unproven_utils = [u.id for u in contract.utilities if evaluator.evaluate(u).effect == EFFECT_UNPROVEN]
    invoked_ids = {e["source"].get("utility") for e in evidence if e.get("kind") in _INVOCATION_KINDS and isinstance(e.get("source"), dict)}
    executed = [uid for uid in unproven_utils if uid in invoked_ids]
    unproven_problems: List[str] = []
    if unproven_goals and record.get("status") == "satisfied":
        unproven_problems.append(f"goal(s) {', '.join(unproven_goals)} are UNPROVEN but the record claims satisfied")
    if executed:
        unproven_problems.append(f"UNPROVEN utility(ies) {', '.join(executed)} were invoked")
    markers = [f"goal {g}" for g in unproven_goals] + [f"utility {u}" for u in unproven_utils]
    add("UNPROVEN", not unproven_problems, "; ".join(unproven_problems) if unproven_problems else
        ("markers: " + ", ".join(markers) if markers else "no UNPROVEN markers"))

    # SIGNATURE: who produced the record. Absent attestation passes unless a signer is required.
    attestation = record.get("attestation")
    if attestation is None:
        add("SIGNATURE", signer is None, "record is unsigned" + (f"; signer {signer} required" if signer else ""))
    else:
        try:
            who = signing.verify_attestation(attestation, ref, run, record.get("ledger_head"), record.get("status"))
        except signing.SigningError as e:
            add("SIGNATURE", False, str(e))
        else:
            if signer is not None and who != signer:
                add("SIGNATURE", False, f"signed by {who}, not the required {signer}")
            else:
                add("SIGNATURE", True, f"signed by {who}")

    # BUDGET: re-counted from the evidence, not taken from the record's own report.
    ceilings = LimitEvaluator.budgets(contract)
    invoked = [e["source"].get("utility") for e in evidence if e.get("kind") in _INVOCATION_KINDS]
    over: List[str] = []
    if "calls" in ceilings and len(invoked) > ceilings["calls"]:
        over.append(f"calls {len(invoked)} > {ceilings['calls']}")
    if "spend" in ceilings:
        spend = sum((utilities[u].cost or 0) for u in invoked if isinstance(u, str) and u in utilities)
        if spend > ceilings["spend"]:
            over.append(f"spend {spend} > {ceilings['spend']}")
    if "wall_time_ms" in ceilings:
        used = _budget_used(record, "wall_time_ms")
        if isinstance(used, bool) or not isinstance(used, (int, float)) or used > ceilings["wall_time_ms"]:
            over.append(f"wall_time_ms {used} > {ceilings['wall_time_ms']}")
    if "tokens" in ceilings:
        # Re-summed from the evidence; the ceiling is enforced before the next call, so
        # the last invocation may carry the run past it by at most its own usage. What
        # must hold: every invocation but the last started under the ceiling.
        counted = [e["source"].get("tokens", 0) for e in evidence if e.get("kind") in _INVOCATION_KINDS]
        running = 0
        for idx, t in enumerate(counted):
            if running >= ceilings["tokens"]:
                over.append(f"tokens invocation #{idx} started at {running} >= {ceilings['tokens']}")
                break
            running += t if isinstance(t, int) and not isinstance(t, bool) else 0
    if "deadline" in ceilings:
        used = _budget_used(record, "deadline")
        if isinstance(used, bool) or not isinstance(used, int) or used > ceilings["deadline"]:
            over.append(f"deadline last invocation at {used} > {ceilings['deadline']}")
    add("BUDGET", not over, "; ".join(over) if over else f"ceilings={ceilings or 'none'}")

    # PLAN: planning decisions are declared nondeterminism; each is digest-bound.
    plans = record.get("plan") if record.get("plan") is not None else []
    plan_bad: List[str] = []
    if not isinstance(plans, list):
        plan_bad.append("plan is not a list")
        plans = []
    for i, p in enumerate(plans):
        body = {k: v for k, v in _d(p).items() if k != "digest"}
        if not isinstance(p, dict) or not _finite(p) or ir.digest({**body, "contract": ref, "run": run}) != p.get("digest"):
            plan_bad.append(f"#{i}")
    add("PLAN", not plan_bad, ("digest does not recompute: " + ", ".join(plan_bad)) if plan_bad
        else f"{len(plans)} decisions")

    # COMPLETION: the last word is an evidence_check over a fresh observation.
    final = evidence[-1] if evidence else {}
    observation: Optional[Dict[str, Any]] = None
    claim = _d(final.get("claim"))
    response = claim.get("response")
    if final.get("kind") != "evidence_check":
        add("COMPLETION", False, "record does not end with an evidence_check")
    else:
        idx = by_digest.get(claim.get("observation")) if isinstance(claim.get("observation"), str) else None
        if idx is None or evidence[idx].get("kind") != "state_observation":
            add("COMPLETION", False, f"evidence_check names observation {claim.get('observation')}, not in the record")
        elif any(e.get("kind") == "mutation_action" for e in evidence[idx + 1:]):
            add("COMPLETION", False, "goals were judged on state observed before the last mutation")
        elif not isinstance(response, dict) or response.get("evidence") != claim.get("observation"):
            add("COMPLETION", False, "response facts are not those of the named observation")
        else:
            observation = evidence[idx]
            add("COMPLETION", True, f"observation={observation['id']} after the last mutation")

    if observation is None:
        add("GOALS", False, "no admissible observation to judge")
        add("EVIDENCE_POLICY", False, "no admissible observation to judge")
    else:
        state = observation["claim"]
        unmet = []
        for g in contract.goals:
            try:
                holds = goals.evaluate(g.expression, state)
            except goals.GoalSyntaxError:
                holds = False
            if not holds:
                unmet.append(g.id)
        add("GOALS", not unmet, f"unmet: {', '.join(unmet)}" if unmet else f"{len(contract.goals)} goals hold")

        context = dict(state)
        context["response"] = response
        policy = contract.evidence_policy
        required = set(policy.required) if policy.required is not None else None
        expected = []
        for req in contract.evidence_requirements:
            if required is not None and req.id not in required:
                continue
            try:
                passed = goals.evaluate(req.assertion, context)
            except goals.GoalSyntaxError:
                passed = False
            expected.append({"id": req.id, "assertion": req.assertion, "passed": passed})
        failing = [c["id"] for c in expected if not c["passed"]]
        # Compare canonical forms: `1` is not `true` in the record.
        if ir.canonical_json({"r": claim.get("requirements")}) != ir.canonical_json({"r": expected}):
            add("EVIDENCE_POLICY", False, "recorded requirement results differ from re-evaluation")
        else:
            add("EVIDENCE_POLICY", not failing, f"unmet: {', '.join(failing)}" if failing
                else f"{len(expected)} requirements hold")

    add("STATUS", record.get("status") == "satisfied", f"status={record.get('status')}")
