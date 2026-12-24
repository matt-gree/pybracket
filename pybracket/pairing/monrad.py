from __future__ import annotations

from typing import Any

from ..errors import ValidationError
from ..models.participant import Participant
from .matching import pair_fewest_rematches

__all__ = [
    "monrad_pairings",
    "rank_participants",
    "assign_bye",
]


def rank_participants(
    participants: list[Participant], scores: dict[Any, float]
) -> list[Participant]:
    """Rank by score descending, then by seed ascending (better seed breaks ties)."""
    return sorted(participants, key=lambda p: (-scores.get(p.id, 0.0), p.seed))


def assign_bye(
    ranked: list[Participant], had_bye: set[Any]
) -> tuple[list[Participant], Any | None]:
    """Remove the bye recipient: the lowest-ranked player who has not yet had a bye."""
    if len(ranked) % 2 == 0:
        return ranked, None
    for participant in reversed(ranked):
        if participant.id not in had_bye:
            remaining = [p for p in ranked if p.id != participant.id]
            return remaining, participant.id
    # Everyone already had a bye: give it to the lowest-ranked player.
    bye_id = ranked[-1].id
    return ranked[:-1], bye_id


def monrad_pairings(
    participants: list[Participant],
    scores: dict[Any, float],
    played: set[frozenset[Any]],
    had_bye: set[Any],
    allow_bye: bool = True,
) -> tuple[list[tuple[Any, Any]], Any | None]:
    """Monrad pairing: rank by standings and pair nearest neighbours, avoiding rematches."""
    ranked = rank_participants(participants, scores)
    bye_id: Any | None = None
    if len(ranked) % 2 == 1:
        if not allow_bye:
            raise ValidationError("Odd number of players but byes are disabled.")
        ranked, bye_id = assign_bye(ranked, had_bye)

    order = [p.id for p in ranked]
    return pair_fewest_rematches(order, played), bye_id
