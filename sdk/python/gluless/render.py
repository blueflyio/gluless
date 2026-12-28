"""NSS: the `.glu` text is a projection of the IR, never the source.

`render(contract)` emits canonical `.glu` for a contract. The grammar carries
Goals (as target lines), Limits, Utility ids and evidence assertions, and
nothing else: no transports, ids, descriptions, versions, costs or evidence
policy. So the projection is exact only for contracts that live inside that
subset; for everything else `losses(contract)` names what the text drops, and
`gluless render` prints ROUNDTRIP=EXACT or ROUNDTRIP=PROJECTION with the list.
Exactness is proven by digest: parse(render(c)) must equal c.

Rendering is deterministic: one goal block per Goal, Limits, Utilities and
evidence under the first block (the parser concatenates them in order and
assigns `limit-N` / `evidence-N` ids), four-space indentation, LF newlines.
"""

from __future__ import annotations

from typing import List

from gluless import ir
from gluless import parser as glu_parser
from gluless.models import Contract

_FORBIDDEN = set("{}\n")


def _line_ok(text: str) -> bool:
    return bool(text.strip()) and not (_FORBIDDEN & set(text)) and not text.lstrip().lower().startswith(("target:", "limits:", "utilities:", "evidence:"))


def losses(contract: Contract) -> List[str]:
    """What the `.glu` projection cannot carry for this contract, as stable one-line reasons."""
    out: List[str] = []
    if not contract.goals:
        out.append("contract has no Goal: .glu needs at least one goal block")
    elif contract.id != contract.goals[0].id:
        out.append(f"contract id {contract.id!r} differs from the first Goal id {contract.goals[0].id!r} (the parser uses the first Goal id)")
    for g in contract.goals:
        if g.description is not None or g.version != "1.0.0":
            out.append(f"goal {g.id}: description/version are not expressible")
        if not all(_line_ok(line) for line in g.expression.split("\n")):
            out.append(f"goal {g.id}: expression has a line the grammar cannot carry (empty, braces, or a section keyword)")
    for i, lim in enumerate(contract.limits, start=1):
        if lim.id != f"limit-{i}":
            out.append(f"limit {lim.id!r}: the parser names it 'limit-{i}'")
        if lim.description is not None or lim.version != "1.0.0":
            out.append(f"limit {lim.id}: description/version are not expressible")
        try:
            glu_parser.parse(f"limits {{\n    {lim.action_pattern}\n}}\n")
        except glu_parser.ParseError:
            out.append(f"limit {lim.id}: rule {lim.action_pattern!r} is outside the .glu limit grammar")
    for u in contract.utilities:
        stub = glu_parser._stub_utility(u.id)  # noqa: SLF001 - the parser's own projection of an id
        if ir.digest(u) != ir.digest(stub):
            out.append(f"utility {u.id}: binding, type, effect, cost or description are not expressible (text carries the id only)")
    for i, e in enumerate(contract.evidence_requirements, start=1):
        if e.id != f"evidence-{i}":
            out.append(f"evidence {e.id!r}: the parser names it 'evidence-{i}'")
        if e.description is not None or e.version != "1.0.0":
            out.append(f"evidence {e.id}: description/version are not expressible")
        if not _line_ok(e.assertion):
            out.append(f"evidence {e.id}: assertion cannot be one .glu line")
    if contract.evidence_policy.required is not None:
        out.append("evidence_policy.required is not expressible")
    return out


def render(contract: Contract) -> str:
    """Canonical `.glu` projection of the contract."""
    out: List[str] = []
    goals = list(contract.goals)
    for idx, g in enumerate(goals):
        out.append(f"goal {g.id} {{")
        out.append("    target:")
        for line in g.expression.split("\n"):
            out.append(f"        {line.strip()}" if line.strip() else "        true")
        if idx == 0:
            if contract.limits:
                out.append("")
                out.append("    limits:")
                out += [f"        {lim.action_pattern.strip()}" for lim in contract.limits]
            if contract.utilities:
                out.append("")
                out.append("    utilities:")
                out += [f"        {u.id}" for u in contract.utilities]
            if contract.evidence_requirements:
                out.append("")
                out.append("    evidence:")
                out += [f"        {e.assertion.strip()}" for e in contract.evidence_requirements]
        out.append("}")
        out.append("")
    if not goals and contract.limits:
        out.append("limits {")
        out += [f"    {lim.action_pattern.strip()}" for lim in contract.limits]
        out.append("}")
        out.append("")
    return "\n".join(out)


def roundtrip(contract: Contract):
    """(text, exact, re-parsed contract or None). Exact means parse(render(c)) has c's digest."""
    text = render(contract)
    try:
        again = glu_parser.parse(text)
    except glu_parser.ParseError:
        return text, False, None
    return text, ir.digest(again) == ir.digest(contract), again
