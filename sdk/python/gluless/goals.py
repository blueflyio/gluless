"""The goal language: deterministic predicates over observed state.

Goals and evidence assertions are both written in it. Parsing happens in the
contract.validate step, so an expression the runtime cannot evaluate is a
static error before any I/O, never a silent False at run time.

    conj        pred (("and" | newline) pred)*
    pred        path OP literal          ==  !=  <  <=  >  >=
              | exists path              the path resolves (value may be null)
              | path observed            evidence spelling of `exists`
              | path valid               the value at <path>.valid is exactly true
              | all path: pred           <path> is a NON-EMPTY list and pred holds
                                         for every element (paths relative to it)
    literal     number | "string" | 'string' | true | false | null | bareword

No coercion, ever (the doc's JavaScript lesson): a number equals only a number,
a boolean only a boolean, a string only a string; ordering compares numbers
only; booleans are never numbers. A path that does not resolve makes its
predicate false, including `!=`. `all` over an empty list is false, because a
Goal satisfied by the absence of every item is how a vacuous run proves done.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, List, Tuple, Union

from lark import Lark, Token, Transformer
from lark.exceptions import LarkError

GRAMMAR = r"""
    start: _NL* pred ((_NL* _AND _NL* | _NL+) pred)* _NL*

    ?pred: comparison | exists | observed | valid | all_

    comparison: path OP literal
    exists: "exists" path
    observed: path "observed"
    valid: path "valid"
    all_: "all" path ":" pred

    path: SEG ("." SEG)*

    literal: SIGNED_NUMBER -> number
           | STRING        -> string
           | "true"        -> true
           | "false"       -> false
           | "null"        -> null
           | BAREWORD      -> bareword

    OP: "==" | "!=" | "<=" | ">=" | "<" | ">"
    SEG: /(?!(and|exists|all|observed|valid|true|false|null)\b)[A-Za-z_][A-Za-z0-9_\-]*/
    BAREWORD: /(?!(and|true|false|null)\b)[A-Za-z_][A-Za-z0-9_.\-]*/
    STRING: /"[^"\n]*"/ | /'[^'\n]*'/
    _NL: /\r?\n/
    _AND: /\band\b/

    %import common.SIGNED_NUMBER
    %ignore /[ \t]+/
"""


class GoalSyntaxError(ValueError):
    """An expression outside the goal language. Raised before any I/O."""


_MISSING = object()


@dataclass(frozen=True)
class Path:
    parts: Tuple[str, ...]

    def resolve(self, value: Any) -> Any:
        for part in self.parts:
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return _MISSING
        return value


@dataclass(frozen=True)
class Compare:
    path: Path
    op: str
    literal: Any


@dataclass(frozen=True)
class Exists:
    path: Path


@dataclass(frozen=True)
class Valid:
    path: Path


@dataclass(frozen=True)
class All:
    path: Path
    pred: "Pred"


Pred = Union[Compare, Exists, Valid, All]


class _Build(Transformer):
    def path(self, parts: List[Token]) -> Path:
        return Path(tuple(str(p) for p in parts))

    def number(self, items):
        text = str(items[0])
        return float(text) if any(c in text for c in ".eE") else int(text)

    def string(self, items):
        return str(items[0])[1:-1]

    def true(self, _):
        return True

    def false(self, _):
        return False

    def null(self, _):
        return None

    def bareword(self, items):
        return str(items[0])

    def comparison(self, items):
        return Compare(items[0], str(items[1]), items[2])

    def exists(self, items):
        return Exists(items[0])

    def observed(self, items):
        return Exists(items[0])

    def valid(self, items):
        return Valid(items[0])

    def all_(self, items):
        return All(items[0], items[1])

    def start(self, items):
        return [i for i in items if not isinstance(i, Token)]


_PARSER = Lark(GRAMMAR, parser="earley", lexer="dynamic")


UNPROVEN_PREFIX = "unproven "


def is_unproven(expression: str) -> bool:
    """A goal written `unproven <expr>` is a marker: it parses and evaluates like
    <expr> but a contract carrying it may not run autonomously."""
    return isinstance(expression, str) and expression.lstrip().lower().startswith(UNPROVEN_PREFIX)


def strip_unproven(expression: str) -> str:
    return expression.lstrip()[len(UNPROVEN_PREFIX):] if is_unproven(expression) else expression


@lru_cache(maxsize=1024)
def parse(expression: str) -> Tuple[Pred, ...]:
    """Parse an expression into a conjunction of predicates."""
    if not expression or not expression.strip():
        raise GoalSyntaxError("empty expression")
    expression = strip_unproven(expression)
    if not expression.strip():
        raise GoalSyntaxError("empty expression after unproven marker")
    try:
        preds = _Build().transform(_PARSER.parse(expression))
    except LarkError as e:
        raise GoalSyntaxError(f"not in the goal language: {expression!r}") from e
    return tuple(preds)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _equal(value: Any, literal: Any) -> bool:
    if literal is None:
        return value is None
    if isinstance(literal, bool):
        return isinstance(value, bool) and value is literal
    if _is_number(literal):
        return _is_number(value) and value == literal
    return isinstance(value, str) and value == literal


def _holds(pred: Pred, state: Any) -> bool:
    if isinstance(pred, Exists):
        return pred.path.resolve(state) is not _MISSING
    if isinstance(pred, Valid):
        return pred.path.resolve(state) is not _MISSING and Path(pred.path.parts + ("valid",)).resolve(state) is True
    if isinstance(pred, All):
        items = pred.path.resolve(state)
        return isinstance(items, list) and len(items) > 0 and all(_holds(pred.pred, item) for item in items)
    value = pred.path.resolve(state)
    if value is _MISSING:
        return False
    if pred.op == "==":
        return _equal(value, pred.literal)
    if pred.op == "!=":
        return not _equal(value, pred.literal)
    if not (_is_number(value) and _is_number(pred.literal)):
        return False
    return {
        "<": value < pred.literal,
        "<=": value <= pred.literal,
        ">": value > pred.literal,
        ">=": value >= pred.literal,
    }[pred.op]


def evaluate(expression: str, state: Any) -> bool:
    """True only when every predicate holds. Raises GoalSyntaxError on bad input."""
    return all(_holds(p, state) for p in parse(expression))
