"""Budgets as Limits (BAT): the runtime accounts spend, calls and time itself.

A budget is checked BEFORE every invocation, observations included, so an
exhausted budget stops the run before the call, never after it in a monitor.
Cost is charged when a call is attempted: a failed call still spent.

    budget calls <n>          at most n invocations in the run
    budget wall_time_ms <n>   at most n ms of active run time (approval waits excluded)
    budget spend <n>          sum of Utility.cost over invocations; a utility
                              with undeclared cost (null) is refused
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional

from gluless.limits import LimitEvaluator
from gluless.models import Contract, Utility


class BudgetExceededError(Exception):
    """An invocation would exceed a declared budget. Raised before I/O."""


@dataclass
class BudgetAccount:
    ceilings: Dict[str, int]
    clock: Callable[[], float] = time.monotonic
    calls: int = 0
    spend: int = 0
    elapsed_ms: int = 0
    _started: Optional[float] = field(default=None, repr=False)

    @classmethod
    def for_contract(cls, contract: Contract, clock: Callable[[], float] = time.monotonic) -> "BudgetAccount":
        return cls(LimitEvaluator.budgets(contract), clock)

    def start(self) -> None:
        self._started = self.clock()

    def _now_ms(self) -> int:
        if self._started is None:
            return self.elapsed_ms
        return self.elapsed_ms + round((self.clock() - self._started) * 1000)

    def pause(self) -> None:
        """Fold active time into elapsed_ms (on stop or wait) so it persists."""
        self.elapsed_ms = self._now_ms()
        self._started = None

    def remaining_seconds(self) -> Optional[float]:
        if "wall_time_ms" not in self.ceilings:
            return None
        return max(0.0, (self.ceilings["wall_time_ms"] - self._now_ms()) / 1000.0)

    def check(self, utility: Utility) -> None:
        c = self.ceilings
        if "calls" in c and self.calls + 1 > c["calls"]:
            raise BudgetExceededError(f"Budget exhausted: calls {self.calls}/{c['calls']}; {utility.id} not invoked")
        if "wall_time_ms" in c and self._now_ms() >= c["wall_time_ms"]:
            raise BudgetExceededError(
                f"Budget exhausted: wall_time_ms {self._now_ms()}/{c['wall_time_ms']}; {utility.id} not invoked"
            )
        if "spend" in c:
            if utility.cost is None:
                raise BudgetExceededError(f"{utility.id} declares no cost; refused under a spend budget")
            if self.spend + utility.cost > c["spend"]:
                raise BudgetExceededError(
                    f"Budget exhausted: spend {self.spend}+{utility.cost} > {c['spend']}; {utility.id} not invoked"
                )

    def charge(self, utility: Utility) -> None:
        self.calls += 1
        self.spend += utility.cost or 0

    def report(self) -> Dict[str, Dict[str, int]]:
        used = {"calls": self.calls, "spend": self.spend, "wall_time_ms": self._now_ms()}
        return {dim: {"limit": ceiling, "used": used[dim]} for dim, ceiling in self.ceilings.items()}

    def to_state(self) -> Dict[str, int]:
        return {"calls": self.calls, "spend": self.spend, "elapsed_ms": self._now_ms()}

    def restore(self, state: Dict[str, int]) -> None:
        self.calls = int(state.get("calls", 0))
        self.spend = int(state.get("spend", 0))
        self.elapsed_ms = int(state.get("elapsed_ms", 0))
