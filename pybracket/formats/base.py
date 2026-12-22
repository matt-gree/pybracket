from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..errors import ValidationError
from ..models.enums import BracketSide, MatchStatus
from ..models.match import Match
from ..models.participant import Participant
from ..seeding.algorithms import assert_protected_seeds, seed_slots, standard_bracket_positions
from ..utils.math import next_power_of_2

__all__ = [
    "Arrange",
    "IdGen",
    "build_standard_bracket",
    "check_elim_options",
    "make_match",
    "seat_by_seed",
]

# A last adjustment to the seated slots, in place. A tournament phase uses it to undo first-round
# rematches between players from the same pool.
Arrange = Callable[[list[Participant | None]], None]


class IdGen:
    """Monotonic match-id generator."""

    def __init__(self, start: int = 1) -> None:
        self._next = start

    def __call__(self) -> int:
        value = self._next
        self._next += 1
        return value


def make_match(
    match_id: int,
    round_number: int,
    bracket_side: BracketSide,
    participant1_id: Any | None = None,
    participant2_id: Any | None = None,
    metadata: dict[str, Any] | None = None,
) -> Match:
    return Match(
        id=match_id,
        round_number=round_number,
        bracket_side=bracket_side,
        participant1_id=participant1_id,
        participant2_id=participant2_id,
        winner_id=None,
        loser_id=None,
        advancement_type=None,
        next_winner_match_id=None,
        next_loser_match_id=None,
        status=MatchStatus.PENDING,
        metadata=metadata if metadata is not None else {},
    )


def build_standard_bracket(
    ordered_slots: list[Participant | None],
    id_gen: Callable[[], int],
    bracket_side: BracketSide = BracketSide.WINNERS,
    max_rounds: int | None = None,
) -> tuple[list[Match], list[list[int]], int]:
    """Build a single-elimination tree from ordered slots (length = power of two).

    Returns (matches, round_match_ids, final_match_id). `round_match_ids[r]` lists the match
    ids of round r+1 in order, which doubles as the per-round loser provenance for the LB.

    ``max_rounds`` caps the number of rounds emitted (for a *truncated* / qualifier bracket
    that stops once a top-N is decided). The last emitted round's winners have no next match.
    """
    size = len(ordered_slots)
    num_rounds = size.bit_length() - 1  # log2(size)
    if max_rounds is not None:
        num_rounds = min(num_rounds, max_rounds)
    by_id: dict[int, Match] = {}
    matches: list[Match] = []
    round_match_ids: list[list[int]] = []

    # Round 1: concrete participants from the seeded slots.
    first: list[int] = []
    for i in range(0, size, 2):
        p1 = ordered_slots[i]
        p2 = ordered_slots[i + 1]
        m = make_match(
            id_gen(),
            1,
            bracket_side,
            participant1_id=p1.id if p1 is not None else None,
            participant2_id=p2.id if p2 is not None else None,
        )
        matches.append(m)
        by_id[m.id] = m
        first.append(m.id)
    round_match_ids.append(first)

    # Subsequent rounds: winners of two prior matches meet.
    prev = first
    for r in range(2, num_rounds + 1):
        current: list[int] = []
        for k in range(len(prev) // 2):
            m = make_match(id_gen(), r, bracket_side)
            matches.append(m)
            by_id[m.id] = m
            current.append(m.id)
            by_id[prev[2 * k]].next_winner_match_id = m.id
            by_id[prev[2 * k + 1]].next_winner_match_id = m.id
        round_match_ids.append(current)
        prev = current

    final_id = prev[0]
    return matches, round_match_ids, final_id


def check_elim_options(
    protected_seeds: int, bye_rounds: dict[int, int] | None, survivors: int | None
) -> None:
    """Refuse option pairs that each decide the shape of an elimination bracket."""
    if bye_rounds is not None and protected_seeds:
        raise ValidationError(
            "protected_seeds and bye_rounds cannot be combined; bye_rounds fully "
            "determines the round structure."
        )
    if bye_rounds is not None and survivors is not None:
        raise ValidationError("survivors (truncation) cannot be combined with bye_rounds.")
    if survivors is not None and protected_seeds:
        raise ValidationError("survivors (truncation) cannot be combined with protected_seeds.")


def seat_by_seed(
    ordered: list[Participant], protected_seeds: int = 0, arrange: Arrange | None = None
) -> list[Participant | None]:
    """Slots for a seed-ordered field, padded to a power of two with ``None`` (a bye)."""
    size = next_power_of_2(len(ordered))
    if protected_seeds:
        assert_protected_seeds(
            [pos if pos <= len(ordered) else None for pos in standard_bracket_positions(size)],
            protected_seeds,
            size,
        )
    slots = seed_slots(ordered, size)
    if arrange is not None:
        arrange(slots)
    return slots
