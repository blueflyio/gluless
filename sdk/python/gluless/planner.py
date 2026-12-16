"""Planners: the replaceable half of the next-valid-action loop (NVA).

The runtime owns everything deterministic: it validates the contract, builds
the menu of actions the Limits permit, re-authorizes whatever is chosen,
accounts budgets, executes, re-observes and judges the Goals. A planner owns
exactly one decision: which permitted action to take next. Swapping planners
never changes one byte of the contract and can never widen authority.

Two rules keep that true (CNA and MOPD from the plan):

* The menu holds only actions the Limits would allow or allow with approval.
  A denied Utility is never offered, so no planner, model-driven or not, can
  propose it. When nothing on the contract is permitted the runtime blocks on
  the Limit itself, not on the planner.
* A proposal that names anything off the menu is a PlannerError: the run
  fails before any I/O. The runtime then authorizes the chosen action again,
  so the planner's choice is never the policy decision.

Every planning decision is recorded with its menu and a digest (declared
nondeterminism, DND): a model planner's choice is an input to the run, and a
run record must show what it was offered and what it picked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from gluless import goals
from gluless.models import Contract, Utility

AUTHORITY_ALLOW = "allow"
AUTHORITY_APPROVAL = "approval_required"


class PlannerError(Exception):
    """A planner proposed something the runtime will not consider. Fails closed."""


@dataclass(frozen=True)
class Candidate:
    """One permitted next action, as the runtime offers it to a planner."""

    utility: Utility
    authority: str  # AUTHORITY_ALLOW | AUTHORITY_APPROVAL; denied utilities are never candidates
    index: int  # declaration order in the contract
    tried: int  # how many times this run already invoked it as a mutation
    relevance: int  # goal-relevance score (see goal_relevance); 0 when unknown

    def summary(self) -> Dict[str, Any]:
        return {
            "utility": self.utility.id,
            "authority": self.authority,
            "side_effects": self.utility.side_effects.value,
            "tried": self.tried,
            "relevance": self.relevance,
        }


@dataclass(frozen=True)
class PlanView:
    """Everything a planner may see. A copy: mutating it changes nothing."""

    contract_ref: str
    step: int
    state: Dict[str, Any]
    unmet_goals: Tuple[Tuple[str, str], ...]  # (goal id, expression)
    menu: Tuple[Candidate, ...]
    history: Tuple[str, ...]  # utility ids of mutations already sent in this run, in order


@dataclass(frozen=True)
class Proposal:
    utility: str
    rationale: str = ""


class Planner(Protocol):
    name: str

    def propose(self, view: PlanView) -> Optional[Proposal]:
        """Pick one candidate from view.menu, or None when no candidate should run."""
        ...


# ------------------------------------------------------------------ relevance
def goal_paths(expression: str) -> List[Tuple[str, ...]]:
    """Dotted paths an expression reads, outermost first. `all p: q` yields p."""
    try:
        preds = goals.parse(expression)
    except goals.GoalSyntaxError:
        return []
    return [p.path.parts for p in preds]


def _success_schemas(utility: Utility) -> List[Dict[str, Any]]:
    out = []
    for key, schema in utility.transport.responses.items():
        k = str(key).upper()
        if isinstance(schema, dict) and (k == "2XX" or (len(k) == 3 and k.startswith("2") and k.isdigit())):
            out.append(schema)
    return out


def _properties(schema: Dict[str, Any]) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    if isinstance(schema.get("properties"), dict):
        props.update(schema["properties"])
    for combinator in ("allOf", "anyOf", "oneOf"):
        for sub in schema.get(combinator) or []:
            if isinstance(sub, dict):
                props.update(_properties(sub))
    return props


def _covers(schema: Dict[str, Any], path: Sequence[str]) -> int:
    """How many leading segments of `path` the schema declares."""
    depth = 0
    node: Any = schema
    for part in path:
        if not isinstance(node, dict):
            break
        props = _properties(node)
        if part not in props:
            break
        node = props[part]
        depth += 1
    return depth


def goal_relevance(utility: Utility, unmet: Sequence[Tuple[str, str]]) -> int:
    """A deterministic hint, from data already in the IR, that a mutation is
    about an unmet Goal: its declared success response names the state the
    Goal reads. 2 per Goal path the schema declares in full, 1 when only the
    leading segment matches. It ranks; it never authorizes and never proves.
    """
    schemas = _success_schemas(utility)
    if not schemas:
        return 0
    score = 0
    for _, expression in unmet:
        for path in goal_paths(expression):
            best = max(_covers(s, path) for s in schemas)
            if best == len(path):
                score += 2
            elif best > 0:
                score += 1
    return score


# ------------------------------------------------------------------- planners
class FirstPlanner:
    """The v0.1 planner: the first permitted mutation in declaration order."""

    name = "first"

    def propose(self, view: PlanView) -> Optional[Proposal]:
        if not view.menu:
            return None
        return Proposal(view.menu[0].utility.id, "first permitted mutation in declaration order")


class GoalDirectedPlanner:
    """Smallest valid path, deterministically.

    Ranks the menu by: not yet tried in this run; goal relevance; needs no
    approval (a human is asked only when an autonomous path is exhausted);
    declaration order. Same contract, same observations, same choice.
    """

    name = "goal-directed"

    def propose(self, view: PlanView) -> Optional[Proposal]:
        if not view.menu:
            return None
        best = min(
            view.menu,
            key=lambda c: (c.tried, -c.relevance, c.authority != AUTHORITY_ALLOW, c.index),
        )
        why = [
            "untried" if best.tried == 0 else f"tried {best.tried}x",
            f"relevance {best.relevance}",
            "no approval needed" if best.authority == AUTHORITY_ALLOW else "approval required",
        ]
        return Proposal(best.utility.id, ", ".join(why))


@dataclass
class CallablePlanner:
    """Adapter for any external chooser: a model, a symbolic planner, a human UI.

    `choose(view)` returns a utility id from view.menu, or None. Whatever it
    returns is checked by the runtime: an id off the menu fails the run before
    any I/O. Its answer is recorded with the menu it was given.
    """

    choose: Callable[[PlanView], Optional[str]]
    name: str = "callable"
    rationale: str = field(default="external planner choice")

    def propose(self, view: PlanView) -> Optional[Proposal]:
        choice = self.choose(view)
        if choice is None:
            return None
        if not isinstance(choice, str):
            raise PlannerError(f"planner {self.name!r} returned {type(choice).__name__}, not a utility id")
        return Proposal(choice, self.rationale)


PLANNERS: Dict[str, Callable[[], Planner]] = {
    FirstPlanner.name: FirstPlanner,
    GoalDirectedPlanner.name: GoalDirectedPlanner,
}


def build_menu(
    contract: Contract,
    mutations: Sequence[Utility],
    authority: Callable[[Utility], str],
    unmet: Sequence[Tuple[str, str]],
    history: Sequence[str],
) -> Tuple[Candidate, ...]:
    """The permitted next actions. `authority(u)` is the Limit evaluator's
    effect for u; denied utilities are left out."""
    order = {u.id: i for i, u in enumerate(contract.utilities)}
    menu = []
    for u in mutations:
        effect = authority(u)
        if effect not in (AUTHORITY_ALLOW, AUTHORITY_APPROVAL):
            continue
        menu.append(
            Candidate(
                utility=u,
                authority=effect,
                index=order[u.id],
                tried=sum(1 for h in history if h == u.id),
                relevance=goal_relevance(u, unmet),
            )
        )
    return tuple(menu)
