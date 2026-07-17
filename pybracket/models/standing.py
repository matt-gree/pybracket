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
    withdrawn: bool = False
    # Mirrors Participant.withdrawn so a table can be rendered without a second lookup. Under
    # VOID_REMAINING this row has fewer games played than the rest; whether to say so, strike the
    # row through, or ignore it is the caller's call. The library renders nothing.
