import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from gluless.models import Contract, SideEffectType, Utility

EFFECT_ALLOW = "allow"
EFFECT_DENY = "deny"
EFFECT_APPROVAL = "approval_required"
EFFECT_BUDGET = "budget"
#: Marker, not a decision: the selected Utilities are UNPROVEN and may not run autonomously.
EFFECT_UNPROVEN = "unproven"
INT64_MAX = 2**63 - 1

#: Budget dimensions (Budget As Type). `calls` counts invocations, observations
#: included; `wall_time_ms` is active run time; `spend` sums Utility.cost.
BUDGET_DIMENSIONS = ("calls", "wall_time_ms", "spend", "tokens", "deadline")

#: `*`, a dotted reference, or a dotted reference ending in `.*`. Anything else
#: (whitespace inside, quotes, globs mid-path) is not a selector.
_SELECTOR = re.compile(r"^(\*|[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(\.\*)?)$")


class LimitRuleError(ValueError):
    """A limit rule that cannot be parsed. Raised before any I/O."""

    code = "limit.unparseable"


@dataclass
class LimitDecision:
    effect: str  # "allow" | "deny" | "approval_required"
    utility: str
    reason: str
    limit_id: Optional[str] = None
    constraints: List[str] = field(default_factory=list)


class LimitEvaluator:
    """
    Evaluate a utility invocation against Contract Limits.

    Rule forms (case-insensitive):
        allow <selector>
        deny <selector>
        require approval for <selector>
        unproven <selector>            (marker: blocks autonomous execution, reported by surface and verify)

    Selector forms:
        *                    everything
        Ns.*                 namespace / prefix glob (Ns, Ns.x, Ns.x.y)
        Ns.res.action        exact utility id
        action               bare word: matches the utility's final id segment,
                             its side-effect class, or its type ("read"/"mutation")

    Arbitrary substring matching is intentionally NOT supported: an authority
    rule must name what it governs. "allow cities" must not match
    "Ns.cities.delete" by accident, and "allow read" must not match
    "Ns.readiness.read".

    Limits are processed in declaration order; the last matching rule wins,
    which supports the canonical "deny *" then "allow X" pattern.

    Secure default when no rule matches:
        READ / NONE side effects  -> allow
        anything else (incl. UNKNOWN) -> deny
    """

    def __init__(self, contract: Contract):
        self.contract = contract

    @staticmethod
    def _matches(selector: str, utility: Utility) -> bool:
        p = selector.lower().strip()
        uid = utility.id.lower()
        if not p:
            return False
        if p == "*":
            return True
        if p.endswith(".*"):
            prefix = p[:-2].rstrip(".")
            return uid == prefix or uid.startswith(prefix + ".")
        if p == uid:
            return True
        if "." not in p:
            if uid.rsplit(".", 1)[-1] == p:
                return True
            if p == utility.side_effects.value or p == utility.type.value:
                return True
        return False

    @staticmethod
    def parse_budget(action_pattern: str) -> Optional[Tuple[str, int]]:
        """Return (dimension, ceiling) for 'budget <dimension> <n>', None for any
        other rule form, or raise LimitRuleError for a malformed budget."""
        parts = action_pattern.split()
        if not parts or parts[0].lower() != "budget":
            return None
        if len(parts) != 3 or parts[1] not in BUDGET_DIMENSIONS or not re.fullmatch(r"[0-9]+", parts[2]):
            raise LimitRuleError(
                f"Invalid budget '{action_pattern}': expected 'budget <{'|'.join(BUDGET_DIMENSIONS)}> <non-negative integer>'"
            )
        # A ceiling is held as int64, as in every runtime: a larger one is the
        # int64 maximum, which no counter can pass without failing the budget.
        digits = parts[2].lstrip("0") or "0"
        # Compared as text first: int() refuses literals over 4300 digits.
        return parts[1], INT64_MAX if len(digits) > 19 else min(int(digits), INT64_MAX)

    @classmethod
    def budgets(cls, contract: Contract) -> Dict[str, int]:
        """Every declared budget. A dimension declared twice is an error: two
        ceilings for one resource is ambiguity, and ambiguity is not authority."""
        out: Dict[str, int] = {}
        for limit in contract.limits:
            parsed = cls.parse_budget(limit.action_pattern)
            if parsed is None:
                continue
            dimension, ceiling = parsed
            if dimension in out:
                raise LimitRuleError(f"budget '{dimension}' is declared more than once")
            out[dimension] = ceiling
        return out

    @staticmethod
    def parse_rule(action_pattern: str) -> Tuple[str, Optional[str]]:
        """Return (effect, selector) or raise LimitRuleError for an unrecognised rule.
        A budget rule returns (EFFECT_BUDGET, None): it governs amounts, not selectors."""
        if LimitEvaluator.parse_budget(action_pattern) is not None:
            return EFFECT_BUDGET, None
        rule = action_pattern.strip()
        low = rule.lower()
        for prefix, effect in (
            ("deny ", EFFECT_DENY),
            ("allow ", EFFECT_ALLOW),
            ("require approval for ", EFFECT_APPROVAL),
            ("unproven ", EFFECT_UNPROVEN),
        ):
            if low.startswith(prefix):
                selector = rule[len(prefix):].strip()
                if not _SELECTOR.match(selector):
                    raise LimitRuleError(f"Invalid selector '{selector}' in limit rule '{action_pattern}'")
                return effect, selector
        raise LimitRuleError(f"Unrecognised limit rule: '{action_pattern}'")

    def evaluate(self, utility: Utility) -> LimitDecision:
        current_effect = ""
        current_reason = ""
        current_limit_id: Optional[str] = None

        for limit in self.contract.limits:
            effect, selector = self.parse_rule(limit.action_pattern)
            if effect == EFFECT_BUDGET:
                continue
            if self._matches(selector, utility):
                current_effect = effect
                current_limit_id = limit.id
                verb = {EFFECT_DENY: "Denied", EFFECT_ALLOW: "Allowed", EFFECT_APPROVAL: "Approval required", EFFECT_UNPROVEN: "UNPROVEN"}[effect]
                current_reason = f"{verb} by limit '{limit.id}' ({limit.action_pattern})"

        if current_effect:
            return LimitDecision(effect=current_effect, utility=utility.id, reason=current_reason, limit_id=current_limit_id)

        if utility.side_effects in (SideEffectType.NONE, SideEffectType.READ):
            return LimitDecision(
                effect=EFFECT_ALLOW,
                utility=utility.id,
                reason="No limit matched; safe read-only capability permitted by default",
            )
        return LimitDecision(
            effect=EFFECT_DENY,
            utility=utility.id,
            reason=f"No limit matched; mutation/unknown effect '{utility.side_effects.value}' denied by default",
        )
