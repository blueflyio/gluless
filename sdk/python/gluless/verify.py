"""Offline proof checking: re-derive a run's verdict from its record alone.

`prove` says PROVEN=YES at the moment it runs. `verify` lets a different agent,
later, with no network and no trust in the process that ran, check that claim
against the exact contract it names. Every digest is re-derived from content in
the one IR canonical form (gluless.ir); every judgement is made again from the
recorded observation with the same goal language and Limit evaluator the
runtime uses. Nothing here opens a socket.

Checks, in order (each one names what it re-derives):

    RECORD            the record is a run record (RunStore snapshot or Result)
    CONTRACT_DIGEST   '<id>@sha256:<hex>' of the given contract == record's
    CONTRACT_VALID    the contract passes static validation (SACT)
    EVIDENCE          every evidence digest/id recomputes; provenance names this
                      run, contract and contract ref
    LEDGER            the evidence is one hash chain from this run's genesis:
                      each item's `prev` is the digest before it; the chain's
                      head equals the record's ledger_head and, when given,
                      the externally pinned head
    AUTHORITY         every invocation the evidence shows was permitted by the
                      contract's Limits; approval-gated ones carry an approved
                      Approval bound to this contract (and, for mutations, to
                      the re-derived action digest), each Approval's digest
                      recomputes and is used once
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
when the run ended (`prove` prints LEDGER_HEAD), any rewrite is detected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from gluless import goals, ir, validate
from gluless.evidence import evidence_digest, ledger_genesis
from gluless.limits import EFFECT_ALLOW, EFFECT_APPROVAL, LimitEvaluator
from gluless.models import Approval, Contract, UtilityType

#: Evidence kinds that stand for one invocation each.
_INVOCATION_KINDS = {"state_observation": "observation", "mutation_action": "mutation"}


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


def _run_id(record: Dict[str, Any]) -> Optional[str]:
    return record.get("run_id") or record.get("run")


def _budget_used(record: Dict[str, Any], dim: str) -> Optional[int]:
    """Recorded use: a RunStore snapshot keeps {calls, spend, elapsed_ms}; a
    Result keeps {dim: {limit, used}}."""
    budget = record.get("budget") or {}
    if isinstance(budget.get(dim), dict):
        return budget[dim].get("used")
    key = "elapsed_ms" if dim == "wall_time_ms" else dim
    return budget.get(key)


def verify(contract: Contract, record: Dict[str, Any], head: Optional[str] = None) -> Report:
    """Re-derive the run's verdict. `head` pins the ledger head published when
    the run ended; without it the chain is checked for internal consistency."""
    report = Report()
    add = lambda name, ok, detail="": report.checks.append(Check(name, bool(ok), detail))  # noqa: E731

    run = _run_id(record)
    evidence = record.get("evidence")
    if not isinstance(record, dict) or not run or not isinstance(evidence, list):
        add("RECORD", False, "not a run record: needs run_id (or run), contract_ref and an evidence list")
        return report
    add("RECORD", True, f"run={run} status={record.get('status')} evidence={len(evidence)}")

    ref = ir.contract_id_ref(contract)
    add("CONTRACT_DIGEST", record.get("contract_ref") == ref, f"contract={ref}" if record.get("contract_ref") == ref
        else f"record names {record.get('contract_ref')}, contract is {ref}")

    violations = validate.validate(contract)
    add("CONTRACT_VALID", not violations, "; ".join(f"{v.code}: {v.message}" for v in violations))

    # EVIDENCE: integrity and binding of every item.
    bad: List[str] = []
    by_digest: Dict[str, int] = {}
    for i, ev in enumerate(evidence):
        try:
            digest = evidence_digest(ev["kind"], ev["claim"], ev["source"], ev["provenance"])
        except (KeyError, TypeError):
            bad.append(f"#{i} malformed")
            continue
        prov = ev["provenance"]
        if ev.get("digest") != digest:
            bad.append(f"#{i} digest {ev.get('digest')} != {digest}")
        elif ev.get("id") != f"evidence:{digest.split(':', 1)[1][:16]}":
            bad.append(f"#{i} id {ev.get('id')} does not match its digest")
        if prov.get("run") != run or prov.get("contract") != contract.id or prov.get("contract_ref") != ref:
            bad.append(f"#{i} provenance {prov} is not run={run} contract={ref}")
        by_digest[digest] = i
    add("EVIDENCE", not bad, "; ".join(bad) if bad else f"{len(evidence)} digests recompute")

    # LEDGER: one chain from genesis, ending where the record and the pin say.
    link = ledger_genesis(ref, run)
    broken: List[str] = []
    for i, ev in enumerate(evidence):
        prov = ev.get("provenance") if isinstance(ev, dict) else None
        if not isinstance(prov, dict) or prov.get("prev") != link:
            broken.append(f"#{i} prev does not link to {'genesis' if i == 0 else f'#{i - 1}'}")
        link = ev.get("digest") if isinstance(ev, dict) else None
    if record.get("ledger_head") is not None and record.get("ledger_head") != link:
        broken.append(f"record ledger_head {record.get('ledger_head')} is not the chain head {link}")
    if head is not None and head != link:
        broken.append(f"chain head {link} is not the pinned head {head}")
    add("LEDGER", not broken, "; ".join(broken) if broken else
        f"head={link}" + (" (pinned)" if head is not None else ""))

    # AUTHORITY: every invocation shown by the evidence was permitted.
    utilities = {u.id: u for u in contract.utilities}
    evaluator = LimitEvaluator(contract)
    approvals: List[Dict[str, Any]] = []
    for a in record.get("approvals") or []:
        body = {k: v for k, v in a.items() if k != "digest"}
        try:
            model = Approval.model_validate(body)
        except ValueError:
            bad_a = f"approval {a.get('digest')} is not an Approval"
            add("AUTHORITY", False, bad_a)
            break
        if ir.digest(model) != a.get("digest"):
            add("AUTHORITY", False, f"approval digest {a.get('digest')} does not recompute")
            break
        if model.contract == ref and model.decision.value == "approved":
            approvals.append(a)
    else:
        problems: List[str] = []
        unused = list(approvals)
        for i, ev in enumerate(evidence):
            kind = _INVOCATION_KINDS.get(ev.get("kind"))
            if kind is None:
                continue
            uid = (ev.get("source") or {}).get("utility")
            utility = utilities.get(uid)
            if utility is None:
                problems.append(f"#{i} {uid} is not a utility of this contract")
                continue
            if (kind == "mutation") != (utility.type == UtilityType.MUTATION):
                problems.append(f"#{i} {uid} ({utility.type.value}) recorded as {kind}")
                continue
            effect = evaluator.evaluate(utility).effect
            if effect == EFFECT_ALLOW:
                continue
            if effect != EFFECT_APPROVAL:
                problems.append(f"#{i} {uid} is {effect} under the Limits")
                continue
            match = None
            if kind == "mutation":
                claim = ev.get("claim") or {}
                action = ir.digest({"contract": ref, "run": run, "step": claim.get("step"), "kind": "mutation",
                                    "utility": uid, "inputs": claim.get("inputs", {})})
                if claim.get("action") != action:
                    problems.append(f"#{i} {uid} action digest does not recompute")
                    continue
                match = next((a for a in unused if a["action"] == action and a["utility"] == uid), None)
            else:
                match = next((a for a in unused if a["utility"] == uid), None)
            if match is None:
                problems.append(f"#{i} {uid} requires approval and no unused approved Approval binds to it")
                continue
            unused.remove(match)
        add("AUTHORITY", not problems, "; ".join(problems) if problems else
            f"{sum(1 for e in evidence if e.get('kind') in _INVOCATION_KINDS)} invocations permitted, "
            f"{len(approvals) - len(unused)} by approval")

    # BUDGET: re-counted from the evidence, not taken from the record's own report.
    ceilings = LimitEvaluator.budgets(contract)
    invoked = [(e.get("source") or {}).get("utility") for e in evidence if e.get("kind") in _INVOCATION_KINDS]
    over: List[str] = []
    if "calls" in ceilings and len(invoked) > ceilings["calls"]:
        over.append(f"calls {len(invoked)} > {ceilings['calls']}")
    if "spend" in ceilings:
        spend = sum((utilities[u].cost or 0) for u in invoked if u in utilities)
        if spend > ceilings["spend"]:
            over.append(f"spend {spend} > {ceilings['spend']}")
    if "wall_time_ms" in ceilings:
        used = _budget_used(record, "wall_time_ms")
        if used is None or used > ceilings["wall_time_ms"]:
            over.append(f"wall_time_ms {used} > {ceilings['wall_time_ms']}")
    add("BUDGET", not over, "; ".join(over) if over else f"ceilings={ceilings or 'none'}")

    # PLAN: planning decisions are declared nondeterminism; each is digest-bound.
    plan_bad = []
    for i, p in enumerate(record.get("plan") or []):
        body = {k: v for k, v in p.items() if k != "digest"}
        if ir.digest({"contract": ref, "run": run, **body}) != p.get("digest"):
            plan_bad.append(f"#{i} step {p.get('step')}")
    add("PLAN", not plan_bad, ("digest does not recompute: " + ", ".join(plan_bad)) if plan_bad
        else f"{len(record.get('plan') or [])} decisions")

    # COMPLETION: the last word is an evidence_check over a fresh observation.
    final = evidence[-1] if evidence else None
    observation = None
    if final is None or final.get("kind") != "evidence_check":
        add("COMPLETION", False, "record does not end with an evidence_check")
    else:
        claim = final.get("claim") or {}
        idx = by_digest.get(claim.get("observation"))
        if idx is None or evidence[idx].get("kind") != "state_observation":
            add("COMPLETION", False, f"evidence_check names observation {claim.get('observation')}, not in the record")
        elif any(e.get("kind") == "mutation_action" for e in evidence[idx + 1:]):
            add("COMPLETION", False, "goals were judged on state observed before the last mutation")
        elif (claim.get("response") or {}).get("evidence") != claim.get("observation"):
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
        context["response"] = final["claim"].get("response") or {}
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
        recorded = final["claim"].get("requirements")
        failing = [c["id"] for c in expected if not c["passed"]]
        if recorded != expected:
            add("EVIDENCE_POLICY", False, "recorded requirement results differ from re-evaluation")
        else:
            add("EVIDENCE_POLICY", not failing, f"unmet: {', '.join(failing)}" if failing
                else f"{len(expected)} requirements hold")

    add("STATUS", record.get("status") == "satisfied", f"status={record.get('status')}")
    return report
