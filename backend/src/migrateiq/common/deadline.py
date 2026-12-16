"""A time budget for one request.

API Gateway gives an integration 29 seconds. The budget is the smaller of 25 seconds and what
the Lambda has left minus a margin, and is checked between steps. A CPU-bound parse cannot be
interrupted, so the budget is checked before and after it and nothing is stored once it is gone.
"""

from __future__ import annotations

import time
from typing import Any

from migrateiq.common.errors import BudgetExceededError

DEFAULT_BUDGET_SECONDS = 25.0
SAFETY_MARGIN_SECONDS = 2.0


def _monotonic() -> float:
    return time.monotonic()


class Deadline:
    def __init__(self, budget_seconds: float) -> None:
        self.budget = budget_seconds
        self._start = _monotonic()

    @classmethod
    def from_context(
        cls,
        context: Any,
        *,
        budget: float = DEFAULT_BUDGET_SECONDS,
        margin: float = SAFETY_MARGIN_SECONDS,
    ) -> Deadline:
        remaining_ms = getattr(context, "get_remaining_time_in_millis", None)
        if callable(remaining_ms):
            budget = min(budget, remaining_ms() / 1000.0 - margin)
        return cls(budget)

    def remaining(self) -> float:
        return self.budget - (_monotonic() - self._start)

    def check(self) -> None:
        if self.remaining() <= 0:
            raise BudgetExceededError("budget_exceeded")
