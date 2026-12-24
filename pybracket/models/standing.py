from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .enums import AdvancementType

__all__ = ["Standing"]


@dataclass
class Standing:
    participant_id: Any
    rank: int
    wins: int
    losses: int
    draws: int = 0
    points: float = 0.0
    # draws/points populated for standings formats; points is 0 unless a PointsSystem is set.
    advancement_type_counts: dict[AdvancementType, int] = field(default_factory=dict)
    # Tracks how many results were by forfeit, walkover, bye, draw, or normal result.
    # Callers can decide whether to include forfeits in win/loss display.
    tiebreaker_scores: dict[str, float] = field(default_factory=dict)
    # Keyed by each tiebreaker's stable name (Tiebreaker.name), e.g. 'win_count',
    # 'acc:runs:diff' — not the class name, so two accumulators over different stats coexist.
    stat_totals: dict[str, dict[str, float]] = field(default_factory=dict)
    # Accumulated caller-stat totals, for display: {stat_name: {"for": x, "against": y}} over
    # every stat reported on this participant's matches/games (e.g. a table's RF/RA columns).
    # Display-only — the ranking chain reads tiebreakers, not this — and safer than adding a
    # display-only accumulator to the chain, which would silently join the sort key ahead of
    # any relational tiebreaker.
    withdrawn: bool = False
    # Mirrors Participant.withdrawn so a table can be rendered without a second lookup. Under
    # VOID_REMAINING this row has fewer games played than the rest; whether to say so, strike the
    # row through, or ignore it is the caller's call. The library renders nothing.
    no_show: bool = False
    # In a table ended early: they left most of their matches unplayed (or the caller said so), so
    # they rank below everyone else. See SettlePolicy.
    adjustment: float = 0.0
    adjustment_reason: str | None = None
    # What the organizer added or took away with adjust_points, and why. Already counted in
    # ``points`` where the table has them. Without points it moves the rank and leaves ``wins`` as
    # the matches really won.
    decided_in: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Matches (won, lost) by how they were decided, for every ``decided_in`` label reported: an
    # "OTL" column is ``decided_in["overtime"][1]``. They are in ``wins`` and ``losses`` as well.
