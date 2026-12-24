from __future__ import annotations

from typing import Any

from .base import StandingsContext

__all__ = ["MiniLeagueTiebreaker"]


class MiniLeagueTiebreaker:
    """Relational tiebreaker: rank a tied cohort by a sub-table of only their mutual results.

    Run on whoever is level when its turn in the chain comes, never as a score. A tied group is
    ranked by match wins in just the matches played between its members — the standard "results among the tied teams" tiebreaker.
    """

    name = "mini_league"

    def score(self, participant_id: Any, ctx: StandingsContext) -> float:
        # Not a scalar contributor; ranking happens per cohort via cohort_value.
        return 0.0

    def cohort_value(
        self,
        participant_id: Any,
        cohort: set[Any],
        ctx: StandingsContext,
    ) -> float:
        return float(
            sum(n for opp, n in ctx.wins_over.get(participant_id, {}).items() if opp in cohort)
        )

    def to_spec(self) -> dict[str, Any]:
        return {"type": self.name}
