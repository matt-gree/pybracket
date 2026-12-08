from __future__ import annotations

from typing import Any

from ..errors import ValidationError
from ..models.participant import Participant

__all__ = [
    "monrad_pairings",
    "rank_participants",
    "assign_bye",
    "pair_adjacent_with_backtrack",
    "pair_fewest_rematches",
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


PAIRING_SEARCH_BUDGET = 200_000
"""Most search steps one pairing attempt may take before settling for a greedy pairing.

Without a cap the search is exponential when most players have already met (a Swiss run close
to a round robin): 56-64 players took seconds per round. Failed sub-searches are memoized, so
realistic fields finish in far fewer steps than this.
"""


class _BudgetSpent(Exception):
    pass


def _search(
    order: list[Any], played: set[frozenset[Any]], allowed: int, budget: list[int]
) -> list[tuple[Any, Any]] | None:
    """Pair ``order`` with at most ``allowed`` rematches, preferring nearest partners in order.

    The remaining players always keep their original relative order, so the set of who is left
    (plus the rematches still allowed) fully determines a sub-search: failures are memoized on it.
    """
    failed: set[tuple[frozenset[Any], int]] = set()

    def solve(remaining: list[Any], left: int) -> list[tuple[Any, Any]] | None:
        if not remaining:
            return []
        key = (frozenset(remaining), left)
        if key in failed:
            return None
        budget[0] -= 1
        if budget[0] < 0:
            raise _BudgetSpent
        x = remaining[0]
        for idx in range(1, len(remaining)):
            y = remaining[idx]
            cost = 1 if frozenset((x, y)) in played else 0
            if cost > left:
                continue
            sub = solve(remaining[1:idx] + remaining[idx + 1 :], left - cost)
            if sub is not None:
                return [(x, y), *sub]
        failed.add(key)
        return None

    return solve(order, allowed)


def pair_adjacent_with_backtrack(
    order: list[Any], played: set[frozenset[Any]], *, budget: int = PAIRING_SEARCH_BUDGET
) -> list[tuple[Any, Any]] | None:
    """Pair an ordered list, each player with its nearest non-rematch partner; backtrack.

    Returns ``None`` when no rematch-free pairing exists, or when none was found within
    ``budget`` search steps.
    """
    try:
        return _search(order, played, 0, [budget])
    except _BudgetSpent:
        return None


def pair_fewest_rematches(
    order: list[Any], played: set[frozenset[Any]], *, budget: int = PAIRING_SEARCH_BUDGET
) -> list[tuple[Any, Any]]:
    """Pair an ordered list with as few rematches as the search can prove, then nearest partners.

    Tries zero rematches, then one, then two, and so on, sharing one ``budget`` of search steps.
    If the budget runs out first, pairs greedily: each player takes its nearest partner it has
    not met, or its nearest partner when it has met everyone left. The caller can tell which
    pairs are rematches by checking them against ``played``; nothing here hides one.
    """
    remaining_budget = [budget]
    try:
        for allowed in range(len(order) // 2 + 1):
            found = _search(order, played, allowed, remaining_budget)
            if found is not None:
                return found
    except _BudgetSpent:
        pass
    pairs: list[tuple[Any, Any]] = []
    rest = list(order)
    while rest:
        x = rest.pop(0)
        idx = next((i for i, y in enumerate(rest) if frozenset((x, y)) not in played), 0)
        pairs.append((x, rest.pop(idx)))
    return pairs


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
