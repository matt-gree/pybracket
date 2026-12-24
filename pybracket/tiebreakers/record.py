from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .accumulated import check_scope
from .base import StandingsContext

__all__ = ["RecordTiebreaker"]


@dataclass(frozen=True)
class RecordTiebreaker:
    """Share of matches won, a draw counting half: overall, or only those ``within`` a group.

    ``RecordTiebreaker("division")`` is each team's record against its own division, and
    ``RecordTiebreaker("conference")`` against its own conference. It is a share and not a count, so
    teams with different numbers of those matches compare fairly. The usual order in North American
    leagues is head to head, then division record, then conference record::

        [HeadToHeadTiebreaker(), RecordTiebreaker("division"), RecordTiebreaker("conference")]

    Where there are no divisions (or conferences), every match counts.
    """

    within: str | None = None

    def __post_init__(self) -> None:
        check_scope(self.within)

    @property
    def name(self) -> str:
        return f"record:{self.within}" if self.within else "record"

    def score(self, participant_id: Any, ctx: StandingsContext) -> float:
        ctx = ctx.within(self.within)
        played = ctx.matches_played(participant_id)
        won = ctx.wins.get(participant_id, 0) + ctx.draws.get(participant_id, 0) / 2
        return won / played if played else 0.0

    def to_spec(self) -> dict[str, Any]:
        return {"type": "record", "within": self.within}
