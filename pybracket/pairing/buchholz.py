"""Buchholz-seeded fold pairing (the CS2 Major Swiss, "Buchholz system" in esports).

Within each score group, players are ordered by difficulty-so-far — their Buchholz score,
descending — with seed breaking ties, and the group is *folded*: hardest-schedule plays
easiest-schedule, second-hardest plays second-easiest. Rematches are avoided by the shared
backtracking pairer; an odd group's lowest-ordered player floats down, as in Dutch.

The difficulty numbers are the caller's (``advance_swiss_round`` computes them from the
same context Buchholz standings use), so this module stays a pure ordering strategy with
the standard pairing-function shape plus one extra input.
"""
from __future__ import annotations

from itertools import groupby
from typing import Any

from ..models.participant import Participant
from .monrad import assign_bye, pair_adjacent_with_backtrack, rank_participants

__all__ = ["buchholz_fold_pairings", "fold_order"]


def fold_order(members: list[Participant]) -> list[Any]:
    """Adjacency order that pairs a group's ends inward: first vs last, second vs second-last."""
    order: list[Any] = []
    i, j = 0, len(members) - 1
    while i < j:
        order.append(members[i].id)
        order.append(members[j].id)
        i += 1
        j -= 1
    if i == j:
        order.append(members[i].id)
    return order


def buchholz_fold_pairings(
    participants: list[Participant],
    scores: dict[Any, float],
    played: set[frozenset[Any]],
    had_bye: set[Any],
    allow_bye: bool = True,
    difficulty: dict[Any, float] | None = None,
) -> tuple[list[tuple[Any, Any]], Any | None]:
    """Pair score groups hardest-vs-easiest by ``difficulty`` (Buchholz), avoiding rematches."""
    diff = difficulty or {}
    ranked = rank_participants(participants, scores)
    bye_id: Any | None = None
    if len(ranked) % 2 == 1:
        if not allow_bye:
            raise ValueError("Odd number of players but byes are disabled.")
        ranked, bye_id = assign_bye(ranked, had_bye)

    order: list[Any] = []
    carry: list[Participant] = []
    for _, group_iter in groupby(ranked, key=lambda p: scores.get(p.id, 0.0)):
        members = carry + sorted(
            group_iter, key=lambda p: (-diff.get(p.id, 0.0), p.seed)
        )
        carry = []
        if len(members) % 2 == 1:
            carry = [members[-1]]  # lowest difficulty (then worst seed) downfloats
            members = members[:-1]
        order.extend(fold_order(members))
    order.extend(p.id for p in carry)

    pairings = pair_adjacent_with_backtrack(order, played)
    if pairings is None:
        # Fall back to a plain ranked nearest-neighbour pairing ignoring rematch history.
        ranked_ids = [p.id for p in ranked]
        pairings = [(ranked_ids[i], ranked_ids[i + 1]) for i in range(0, len(ranked_ids), 2)]
    return pairings, bye_id
