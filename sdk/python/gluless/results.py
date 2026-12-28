from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from gluless.evidence import Evidence
from gluless.limits import LimitDecision


@dataclass
class Result:
    run: str
    contract: str
    status: str  # "satisfied" | "blocked" | "waiting_for_approval" | "failed"
    goal: Dict[str, Any]
    invocations: List[Dict[str, Any]] = field(default_factory=list)
    limit_decisions: List[Dict[str, Any]] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)
    artifacts: List[Dict[str, Any]] = field(default_factory=list)
    failure: Optional[str] = None
    final_state: Dict[str, Any] = field(default_factory=dict)
    #: '<contract id>@sha256:<hex>': the exact contract this run executed.
    contract_ref: Optional[str] = None
    #: Set when status is waiting_for_approval: {contract, action, utility, kind, run, step}.
    #: An Approval must name `contract` and `action` exactly to authorize the resume.
    pending_approval: Optional[Dict[str, Any]] = None
    #: Approvals applied to this run, each with its own digest.
    approvals: List[Dict[str, Any]] = field(default_factory=list)
    #: Declared budgets and what the run used: {dimension: {limit, used}}.
    budget: Dict[str, Dict[str, int]] = field(default_factory=dict)
    #: Planning decisions (declared nondeterminism): menu offered, choice, digest. Never evidence.
    plan: List[Dict[str, Any]] = field(default_factory=list)
    #: Digest of the run's last evidence: the head of its hash chain. Publish it
    #: (bead metadata, a log) and `gluless verify --head` detects any rewrite of
    #: evidence or approvals (plan records and wall time are outside the chain).
    ledger_head: Optional[str] = None
    #: Present when the runtime had a signing identity: {signer: did:key, payload, signature}
    #: over (contract, run, ledger_head, status). `gluless verify --signer` requires it.
    attestation: Optional[Dict[str, Any]] = None

    def __getitem__(self, item: str) -> Any:
        if item == "status" and self.status == "satisfied":
            return "success"
        if item == "final_state":
            return self.final_state
        try:
            return getattr(self, item)
        except AttributeError as e:
            raise KeyError(item) from e

class ResultBuilder:
    """
    ResultBuilder constructs the terminal Result representation for a run.
    """
    @staticmethod
    def build(
        run_id: str,
        contract_id: str,
        status: str,
        goal_status: Dict[str, Any],
        invocations: List[Dict[str, Any]],
        limit_decisions: List[LimitDecision],
        evidence: List[Evidence],
        failure: Optional[str] = None,
        final_state: Optional[Dict[str, Any]] = None,
        contract_ref: Optional[str] = None,
        pending_approval: Optional[Dict[str, Any]] = None,
        approvals: Optional[List[Dict[str, Any]]] = None,
        budget: Optional[Dict[str, Dict[str, int]]] = None,
        plan: Optional[List[Dict[str, Any]]] = None,
        ledger_head: Optional[str] = None,
        attestation: Optional[Dict[str, Any]] = None,
    ) -> Result:
        # Convert LimitDecision objects to dictionaries
        limit_dicts = []
        for ld in limit_decisions:
            limit_dicts.append({
                "effect": ld.effect,
                "utility": ld.utility,
                "reason": ld.reason,
                "limit_id": ld.limit_id,
                "constraints": ld.constraints
            })

        return Result(
            run=run_id,
            contract=contract_id,
            status=status,
            goal=goal_status,
            invocations=invocations,
            limit_decisions=limit_dicts,
            evidence=evidence,
            failure=failure,
            final_state=final_state or {},
            contract_ref=contract_ref,
            pending_approval=pending_approval,
            approvals=list(approvals or []),
            budget=dict(budget or {}),
            plan=list(plan or []),
            ledger_head=ledger_head,
            attestation=attestation,
        )
