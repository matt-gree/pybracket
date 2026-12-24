from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..errors import ValidationError
from .base import StandingsContext

__all__ = ["CommonOpponentsTiebreaker"]


@dataclass(frozen=True)
class CommonOpponentsTiebreaker:
    """Relational tiebreaker: share of matches won against the opponents every tied team has met.

    For a league where teams don't all play the same opponents. A draw counts half. ``minimum`` is
    how many of those matches each tied team needs, or the tiebreaker is skipped: the NFL asks
    for 4.
    """

    minimum: int = 1

    name = "common_opponents"

    def __post_init__(self) -> None:
        if self.minimum < 1:
            raise ValidationError(f"minimum must be at least 1, got {self.minimum}.")

    def score(self, participant_id: Any, ctx: StandingsContext) -> float:
        # Not a scalar contributor; it only means something among tied teams (cohort_value).
        return 0.0

    def cohort_value(
        self, participant_id: Any, cohort: set[Any], ctx: StandingsContext
    ) -> float:
        shared = set.intersection(*(set(ctx.opponents[pid]) for pid in cohort))
        played = {pid: sum(opp in shared for opp in ctx.opponents[pid]) for pid in cohort}
        if min(played.values()) < self.minimum:
            return 0.0
        points = 0.0
        for opp in shared:
            met = ctx.opponents[participant_id].count(opp)
            net = ctx.head_to_head[participant_id].get(opp, 0)  # wins less losses
            points += (met + net) / 2
        return points / played[participant_id]

    def to_spec(self) -> dict[str, Any]:
        return {"type": self.name, "minimum": self.minimum}
