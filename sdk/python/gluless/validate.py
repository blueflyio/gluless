"""Static authority conformance (SACT): what a contract may express.

`validate` runs before any I/O. It returns every violation, each with a stable
`code` that the language-neutral conformance suite (conformance/v0.1/sact)
asserts, so a second runtime can prove it rejects the same contracts for the
same reasons.

The structural layer (unknown keys, enum values, ir_version, duplicate ids,
dangling evidence policy references) is owned by the Pydantic models; this
module adds the semantic layer the schema cannot express.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Union

from pydantic import ValidationError

from gluless import goals
from gluless.limits import LimitEvaluator, LimitRuleError
from gluless.models import Contract, SideEffectType, UtilityType

#: Selector words that name a category rather than a capability. A category
#: may legitimately be empty ("deny financial" as a guard rail), so these are
#: never reported as unmatched.
CATEGORY_WORDS = frozenset([e.value for e in SideEffectType] + [t.value for t in UtilityType])

#: Side effects a READ or STREAM utility may declare. A "read" that mutates
#: would be observed without authorization; the contract must not express it.
OBSERVING_EFFECTS = frozenset({SideEffectType.NONE, SideEffectType.READ})


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


class ContractInvalidError(ValueError):
    def __init__(self, violations: List[Violation]):
        self.violations = violations
        super().__init__("; ".join(f"{v.code}: {v.message}" for v in violations))


def _selector_matches_anything(selector: str, contract: Contract) -> bool:
    s = selector.strip().lower()
    if s == "*" or s in CATEGORY_WORDS:
        return True
    return any(LimitEvaluator._matches(selector, u) for u in contract.utilities)


def validate(contract: Contract) -> List[Violation]:
    """Return every static violation in an already-constructed Contract."""
    violations: List[Violation] = []

    for u in contract.utilities:
        if u.transport.type == "unresolved" or not u.transport.method:
            violations.append(Violation("utility.unresolved", f"utility '{u.id}' is not bound to a capability source"))
        if u.type in (UtilityType.READ, UtilityType.STREAM) and u.side_effects not in OBSERVING_EFFECTS:
            violations.append(
                Violation(
                    "utility.effect_type_mismatch",
                    f"utility '{u.id}' is typed {u.type.value} but declares side effect '{u.side_effects.value}'",
                )
            )

    for limit in contract.limits:
        try:
            rule = LimitEvaluator.parse_rule(limit.action_pattern)
        except LimitRuleError as e:
            violations.append(Violation(e.code, f"limit '{limit.id}': {e}"))
            continue
        selector = rule[1]
        if selector is not None and not _selector_matches_anything(selector, contract):
            violations.append(
                Violation(
                    "limit.selector_unmatched",
                    f"limit '{limit.id}' ({limit.action_pattern}) names no declared utility",
                )
            )

    try:
        LimitEvaluator.budgets(contract)
    except LimitRuleError as e:
        if "more than once" in str(e):
            violations.append(Violation("budget.conflict", str(e)))

    for goal in contract.goals:
        try:
            goals.parse(goal.expression)
        except goals.GoalSyntaxError as e:
            violations.append(Violation("goal.unparseable", f"goal '{goal.id}': {e}"))

    for req in contract.evidence_requirements:
        try:
            goals.parse(req.assertion)
        except goals.GoalSyntaxError as e:
            violations.append(Violation("evidence.unparseable", f"evidence requirement '{req.id}': {e}"))

    return violations


def check(contract: Contract) -> None:
    """Raise ContractInvalidError if the contract has any static violation."""
    violations = validate(contract)
    if violations:
        raise ContractInvalidError(violations)


def validate_document(document: Union[str, Dict[str, Any]]) -> List[Violation]:
    """Validate a serialized IR document: structural layer, then semantic layer."""
    try:
        if isinstance(document, str):
            contract = Contract.model_validate_json(document)
        else:
            contract = Contract.model_validate(document)
    except ValidationError as e:
        return [Violation("schema", err["msg"] + " at " + ".".join(str(p) for p in err["loc"])) for err in e.errors()]
    return validate(contract)
