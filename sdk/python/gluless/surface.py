"""Authority surface: what a contract could do, decided statically.

Before anyone approves a contract they should see, without running it, every
Utility the planner may reach, the authority decision each one gets, the
effect class it carries, and the ceilings the budgets impose. The report is
derived only from the contract IR and the same LimitEvaluator the runtime
uses, so what it says is what the runtime will decide. Deterministic: the same
contract digest always renders the same report.

    gluless surface --contract <ir.json | .glu --openapi spec>
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from gluless import ir
from gluless.limits import EFFECT_ALLOW, EFFECT_APPROVAL, EFFECT_DENY, EFFECT_UNPROVEN, LimitEvaluator, LimitRuleError
from gluless.models import Contract, SideEffectType, UtilityType
from gluless.validate import validate

MUTATING = {
    SideEffectType.CREATE, SideEffectType.UPDATE, SideEffectType.DELETE, SideEffectType.EXTERNAL_MESSAGE,
    SideEffectType.FINANCIAL, SideEffectType.PRIVILEGE_CHANGE, SideEffectType.INFRASTRUCTURE, SideEffectType.UNKNOWN,
}
#: Order effect classes are listed in: least to most consequential, unknown last.
EFFECT_ORDER = [
    SideEffectType.NONE, SideEffectType.READ, SideEffectType.CREATE, SideEffectType.UPDATE, SideEffectType.DELETE,
    SideEffectType.EXTERNAL_MESSAGE, SideEffectType.FINANCIAL, SideEffectType.PRIVILEGE_CHANGE,
    SideEffectType.INFRASTRUCTURE, SideEffectType.UNKNOWN,
]


@dataclass(frozen=True)
class SurfaceEntry:
    utility: str
    type: str
    effect: str
    decision: str  # allow | approval_required | deny
    limit_id: Optional[str]
    by_default: bool  # no limit matched; the secure default decided
    cost: Optional[int]
    transport: str  # "openapi GET /path", "mcp tool", "a2a skill", "unresolved"


@dataclass
class Surface:
    contract: str
    contract_ref: str
    valid: bool
    violations: List[str]
    entries: List[SurfaceEntry]
    budgets: Dict[str, int]
    goals: List[str]
    evidence_required: List[str]

    # ------------------------------------------------------------ derived
    def by_decision(self, decision: str) -> List[SurfaceEntry]:
        return [e for e in self.entries if e.decision == decision]

    @property
    def reachable(self) -> List[SurfaceEntry]:
        """What the planner may actually invoke: allowed outright or behind an approval."""
        return [e for e in self.entries if e.decision in (EFFECT_ALLOW, EFFECT_APPROVAL)]

    @property
    def autonomous_mutations(self) -> List[SurfaceEntry]:
        """Mutations no human sees before they run. The line an approver reads first."""
        return [e for e in self.entries if e.decision == EFFECT_ALLOW and e.effect in {s.value for s in MUTATING}]

    @property
    def worst_autonomous_effect(self) -> Optional[str]:
        ranked = [e.effect for e in self.autonomous_mutations]
        if not ranked:
            return None
        order = [s.value for s in EFFECT_ORDER]
        return max(ranked, key=order.index)

    def to_dict(self) -> Dict:
        return {
            "contract": self.contract,
            "contract_ref": self.contract_ref,
            "valid": self.valid,
            "violations": list(self.violations),
            "budgets": dict(sorted(self.budgets.items())),
            "goals": list(self.goals),
            "evidence_required": list(self.evidence_required),
            "summary": {
                "utilities": len(self.entries),
                "allow": len(self.by_decision(EFFECT_ALLOW)),
                "approval_required": len(self.by_decision(EFFECT_APPROVAL)),
                "deny": len(self.by_decision(EFFECT_DENY)),
                "unproven": len(self.by_decision(EFFECT_UNPROVEN)),
                "unproven_goals": [g for g in self.goals if g.lstrip().lower().startswith("unproven ")],
                "autonomous_mutations": len(self.autonomous_mutations),
                "worst_autonomous_effect": self.worst_autonomous_effect,
            },
            "entries": [e.__dict__ for e in self.entries],
        }

    def lines(self) -> List[str]:
        """The operator rendering. Stable order, grep-able keys, no color."""
        s = self.to_dict()["summary"]
        out = [
            f"CONTRACT={self.contract}",
            f"CONTRACT_REF={self.contract_ref}",
            f"CONTRACT_VALID={'PASS' if self.valid else 'FAIL'}",
        ]
        out += [f"VIOLATION={v}" for v in self.violations]
        out.append(
            f"SURFACE utilities={s['utilities']} allow={s['allow']} approval={s['approval_required']} deny={s['deny']}"
            + (f" unproven={s['unproven']}" if s["unproven"] else "")
        )
        if s["unproven"] or s["unproven_goals"]:
            parts = []
            if s["unproven_goals"]:
                parts.append(f"{len(s['unproven_goals'])} goal(s)")
            if s["unproven"]:
                parts.append(f"{s['unproven']} utility(ies)")
            out.append("UNPROVEN autonomous execution refused: " + ", ".join(parts))
        out.append(
            f"AUTONOMOUS_MUTATIONS={s['autonomous_mutations']}"
            + (f" worst_effect={s['worst_autonomous_effect']}" if s["worst_autonomous_effect"] else "")
        )
        for dim, ceiling in sorted(self.budgets.items()):
            out.append(f"BUDGET {dim}<={ceiling}")
        if not self.budgets:
            out.append("BUDGET none")
        for decision, title in ((EFFECT_ALLOW, "ALLOW"), (EFFECT_APPROVAL, "APPROVAL"), (EFFECT_DENY, "DENY"), (EFFECT_UNPROVEN, "UNPROVEN")):
            if decision == EFFECT_UNPROVEN and not self.by_decision(decision):
                continue
            group = self.by_decision(decision)
            out.append(f"{title} ({len(group)})")
            order = [e.value for e in EFFECT_ORDER]
            for e in sorted(group, key=lambda x: (order.index(x.effect), x.utility)):
                how = f"limit={e.limit_id}" if e.limit_id else "default"
                cost = f" cost={e.cost}" if e.cost is not None else ""
                out.append(f"  {e.effect:<16} {e.utility:<48} {how}{cost}  [{e.transport}]")
        # Verbatim: whitespace is significant inside quoted literals and between
        # predicates, so a goal is rendered one per line with newlines escaped.
        out += [f"GOAL {g.replace(chr(92), chr(92) * 2).replace(chr(10), chr(92) + 'n')}" for g in self.goals] or ["GOALS none"]
        out.append(
            "EVIDENCE_REQUIRED " + ", ".join(self.evidence_required) if self.evidence_required else "EVIDENCE_REQUIRED none"
        )
        return out


def _transport(u) -> str:
    t = u.transport
    if t.type == "openapi":
        return f"openapi {t.method} {t.path}".rstrip()
    if t.type in ("mcp", "a2a"):
        return f"{t.type} {t.path}".rstrip()
    return t.type or "unresolved"


def surface(contract: Contract) -> Surface:
    """Compute the authority surface of a contract. Never performs I/O."""
    violations = [f"{v.code}: {v.message}" for v in validate(contract)]
    try:
        budgets = LimitEvaluator.budgets(contract)
    except LimitRuleError as e:
        budgets = {}
        violations.append(f"budget: {e}")
    evaluator = LimitEvaluator(contract)
    entries: List[SurfaceEntry] = []
    for u in sorted(contract.utilities, key=lambda x: x.id):
        try:
            d = evaluator.evaluate(u)
            decision, limit_id, by_default = d.effect, d.limit_id, d.limit_id is None
        except LimitRuleError as e:  # unparseable rule: the runtime would refuse before I/O
            decision, limit_id, by_default = EFFECT_DENY, None, True
            violations.append(f"limit: {e}")
        entries.append(
            SurfaceEntry(
                utility=u.id,
                type=u.type.value if isinstance(u.type, UtilityType) else str(u.type),
                effect=u.side_effects.value if isinstance(u.side_effects, SideEffectType) else str(u.side_effects),
                decision=decision,
                limit_id=limit_id,
                by_default=by_default,
                cost=u.cost,
                transport=_transport(u),
            )
        )
    policy = contract.evidence_policy.required
    required = list(policy) if policy is not None else [r.id for r in contract.evidence_requirements]
    return Surface(
        contract=contract.id,
        contract_ref=ir.contract_id_ref(contract),
        valid=not violations,
        violations=violations,
        entries=entries,
        budgets=budgets,
        goals=[g.expression for g in contract.goals],
        evidence_required=required,
    )
