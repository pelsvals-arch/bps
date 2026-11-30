"""Errors raised by the personal bet journal."""

from __future__ import annotations

from betdash.risk.engine import RiskDecision


class RiskBlocked(Exception):
    """Raised when the paper risk engine refuses a journal entry."""

    def __init__(self, decision: RiskDecision):
        self.decision = decision
        reasons = ", ".join(decision.reasons) or "no reason"
        super().__init__(f"risk decision {decision.status}: {reasons}")
