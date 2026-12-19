from __future__ import annotations

"""Bankroll tracking and session performance metrics."""


class BankrollTracker:
    """Track bankroll across a series of bets.

    Args:
        initial: Starting bankroll amount
    """

    def __init__(self, initial: float):
        self._initial = float(initial)
        self._balance = float(initial)
        self._bets: list[tuple[float, float, bool]] = []  # (stake, odds, won)

    @property
    def balance(self) -> float:
        return self._balance

    @property
    def total_bets(self) -> int:
        return len(self._bets)

    def bet(self, stake: float, odds_decimal: float, won: bool) -> None:
        """Record a bet outcome.

        Args:
            stake: Amount wagered
            odds_decimal: Decimal odds at time of bet
            won: Whether the bet won
        """
        if stake <= 0:
            raise ValueError("Stake must be positive")
        if not 1.0 < odds_decimal:
            raise ValueError("Odds must be > 1.0")

        if won:
            profit = stake * (odds_decimal - 1.0)
            self._balance += profit
        else:
            self._balance -= stake

        self._bets.append((stake, odds_decimal, won))

    @property
    def roi(self) -> float | None:
        """Return on investment percentage."""
        total_staked = sum(s for s, _, _ in self._bets)
        if total_staked == 0:
            return None
        net_profit = self._balance - self._initial
        return net_profit / total_staked * 100

    @property
    def win_rate(self) -> float | None:
        """Percentage of bets won."""
        wins = sum(1 for b in self._bets if b[2])
        if len(self._bets) == 0:
            return None
        return wins / len(self._bets) * 100
