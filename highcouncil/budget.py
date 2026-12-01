"""Per-debate budget in abstract cost units.

Checked before every new adapter call. A later paid adapter cannot start a
call whose worst-case estimate would exceed the remaining budget.
"""


class BudgetGuard:
    def __init__(self, limit: float) -> None:
        if limit <= 0:
            raise ValueError("budget limit must be > 0")
        self.limit = limit

    def allows(self, spent: float, reserved: float, estimate: float) -> bool:
        if estimate < 0:
            return False
        return spent + reserved + estimate <= self.limit
