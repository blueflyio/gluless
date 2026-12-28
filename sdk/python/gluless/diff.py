"""Authority diff: what changed between two contracts, in authority terms.

A contract digest tells you *that* something changed. A Contract Decision
Record tells an approver *what* it means: which Utilities are newly allowed,
newly behind an approval, newly denied, which budgets moved, which Goals or
evidence requirements changed. The diff is computed over the authority
surface of each side, never over text, so renames of Limits that leave the
decision unchanged are not changes and a one-character edit that opens a
mutation is.

Rendering is deterministic and byte-identical across runtimes: sorted by
utility id, stable keys, no colour. The lines are the CDR artifact.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from gluless.models import Contract
from gluless.surface import EFFECT_ORDER, Surface, SurfaceEntry, surface

DECISION_RANK = {"deny": 0, "unproven": 0, "approval_required": 1, "allow": 2}


def _widens(before: Optional[str], after: Optional[str]) -> bool:
    """True when authority grew: nothing -> something, or a stricter decision -> a looser one."""
    if after is None:
        return False
    if before is None:
        return after != "deny"
    return DECISION_RANK.get(after, 0) > DECISION_RANK.get(before, 0)


@dataclass
class UtilityChange:
    utility: str
    kind: str  # added | removed | changed
    before: Optional[SurfaceEntry]
    after: Optional[SurfaceEntry]
    widens: bool

    @property
    def fields(self) -> List[str]:
        if self.before is None or self.after is None:
            return []
        out = []
        for name in ("decision", "effect", "type", "limit_id", "cost", "transport"):
            if getattr(self.before, name) != getattr(self.after, name):
                out.append(name)
        return out


@dataclass
class AuthorityDiff:
    before_ref: str
    after_ref: str
    utilities: List[UtilityChange] = field(default_factory=list)
    budgets: Dict[str, List[Optional[int]]] = field(default_factory=dict)  # dim -> [before, after]
    goals_added: List[str] = field(default_factory=list)
    goals_removed: List[str] = field(default_factory=list)
    evidence_added: List[str] = field(default_factory=list)
    evidence_removed: List[str] = field(default_factory=list)
    before_valid: bool = True
    after_valid: bool = True

    @property
    def widening(self) -> List[UtilityChange]:
        return [c for c in self.utilities if c.widens]

    @property
    def changed(self) -> bool:
        return bool(self.utilities or self.budgets or self.goals_added or self.goals_removed
                    or self.evidence_added or self.evidence_removed)

    def to_dict(self) -> Dict:
        return {
            "before": self.before_ref,
            "after": self.after_ref,
            "before_valid": self.before_valid,
            "after_valid": self.after_valid,
            "changed": self.changed,
            "widening": len(self.widening),
            "utilities": [
                {"utility": c.utility, "kind": c.kind, "widens": c.widens, "fields": c.fields,
                 "before": c.before.__dict__ if c.before else None, "after": c.after.__dict__ if c.after else None}
                for c in self.utilities
            ],
            "budgets": {k: {"before": v[0], "after": v[1]} for k, v in sorted(self.budgets.items())},
            "goals": {"added": self.goals_added, "removed": self.goals_removed},
            "evidence_required": {"added": self.evidence_added, "removed": self.evidence_removed},
        }

    def lines(self) -> List[str]:
        """The Contract Decision Record. Stable order, grep-able keys."""
        out = [
            f"BEFORE={self.before_ref}",
            f"AFTER={self.after_ref}",
            f"BEFORE_VALID={'PASS' if self.before_valid else 'FAIL'}",
            f"AFTER_VALID={'PASS' if self.after_valid else 'FAIL'}",
            f"CHANGED={'YES' if self.changed else 'NO'}",
            f"WIDENING={len(self.widening)}",
        ]
        order = [e.value for e in EFFECT_ORDER]
        for c in sorted(self.utilities, key=lambda x: (not x.widens, x.utility)):
            flag = "WIDENS " if c.widens else ""
            if c.kind == "added":
                a = c.after
                out.append(f"{flag}ADDED    {c.utility:<48} {a.decision:<17} {a.effect:<16} [{a.transport}]")
            elif c.kind == "removed":
                b = c.before
                out.append(f"{flag}REMOVED  {c.utility:<48} {b.decision:<17} {b.effect:<16} [{b.transport}]")
            else:
                b, a = c.before, c.after
                parts = []
                for name in c.fields:
                    bv, av = getattr(b, name), getattr(a, name)
                    parts.append(f"{name} {bv}->{av}")
                out.append(f"{flag}CHANGED  {c.utility:<48} " + "; ".join(parts))
        del order
        for dim, (bv, av) in sorted(self.budgets.items()):
            out.append(f"BUDGET   {dim} {bv if bv is not None else 'none'}->{av if av is not None else 'none'}")
        for g in self.goals_removed:
            out.append("GOAL-    " + _escape(g))
        for g in self.goals_added:
            out.append("GOAL+    " + _escape(g))
        for e in self.evidence_removed:
            out.append(f"EVIDENCE- {e}")
        for e in self.evidence_added:
            out.append(f"EVIDENCE+ {e}")
        return out


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def diff_surfaces(before: Surface, after: Surface) -> AuthorityDiff:
    d = AuthorityDiff(before_ref=before.contract_ref, after_ref=after.contract_ref,
                      before_valid=before.valid, after_valid=after.valid)
    b_by = {e.utility: e for e in before.entries}
    a_by = {e.utility: e for e in after.entries}
    for uid in sorted(set(b_by) | set(a_by)):
        b, a = b_by.get(uid), a_by.get(uid)
        if b is None:
            d.utilities.append(UtilityChange(uid, "added", None, a, _widens(None, a.decision)))
        elif a is None:
            d.utilities.append(UtilityChange(uid, "removed", b, None, False))
        elif b != a:
            d.utilities.append(UtilityChange(uid, "changed", b, a, _widens(b.decision, a.decision)))
    for dim in sorted(set(before.budgets) | set(after.budgets)):
        bv, av = before.budgets.get(dim), after.budgets.get(dim)
        if bv != av:
            d.budgets[dim] = [bv, av]
    bg, ag = list(before.goals), list(after.goals)
    d.goals_removed = [g for g in bg if g not in ag]
    d.goals_added = [g for g in ag if g not in bg]
    be, ae = list(before.evidence_required), list(after.evidence_required)
    d.evidence_removed = [e for e in be if e not in ae]
    d.evidence_added = [e for e in ae if e not in be]
    return d


def diff(before: Contract, after: Contract) -> AuthorityDiff:
    return diff_surfaces(surface(before), surface(after))
