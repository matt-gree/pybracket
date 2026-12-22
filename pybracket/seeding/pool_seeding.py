from __future__ import annotations

from typing import Any, TypeVar

from ..models.participant import Participant
from ..utils.math import next_power_of_2
from .algorithms import seed_slots

T = TypeVar("T")

__all__ = [
    "pool_sizes",
    "snake_pool_assignment",
    "qualifier_seed_order",
    "qualifier_slot_order",
]


def pool_sizes(participant_count: int, num_pools: int) -> list[int]:
    """Pool sizes with extras distributed to the earliest pools (A before B)."""
    base = participant_count // num_pools
    extra = participant_count % num_pools
    return [base + (1 if i < extra else 0) for i in range(num_pools)]


def snake_pool_assignment(
    participants: list[Participant], num_pools: int
) -> list[list[Participant]]:
    """Serpentine pool assignment: 1->A, 2->B, ..., P->last, P+1->last, P+2->...->A."""
    ordered = sorted(participants, key=lambda p: p.seed)
    pools: list[list[Participant]] = [[] for _ in range(num_pools)]
    idx = 0
    forward = True
    for p in ordered:
        pools[idx].append(p)
        if forward:
            if idx == num_pools - 1:
                forward = False
            else:
                idx += 1
        else:
            if idx == 0:
                forward = True
            else:
                idx -= 1
    return pools


def qualifier_seed_order(
    ranked_by_pool: list[list[T]],
    advancement_count: int,
    snake_shuffle: bool,
) -> list[T]:
    """Global elimination seed order for pool qualifiers (rank-major, pool winners first).

    Without the shuffle this is rank-major in pool order. With the shuffle, deeper rank
    bands rotate their pool order so that same-pool qualifiers tend toward opposite sides.
    """
    num_pools = len(ranked_by_pool)
    order: list[T] = []
    for rank in range(advancement_count):
        pool_indices = list(range(num_pools))
        if snake_shuffle and rank % 2 == 1:
            # Rotate odd rank bands by half the pools so a pool's runner-up does not land
            # adjacent (in standard seeding) to that pool's winner.
            shift = num_pools // 2
            pool_indices = pool_indices[shift:] + pool_indices[:shift]
        for pool in pool_indices:
            if rank < len(ranked_by_pool[pool]):
                order.append(ranked_by_pool[pool][rank])
    return order


def qualifier_slot_order(
    ranked_by_pool: list[list[Participant]],
    advancement_count: int,
    snake_shuffle: bool,
) -> list[Participant | None]:
    """Bracket slot order (length = next power of two) for pool qualifiers.

    When `snake_shuffle` is set, a repair pass removes any first-round match that would pit
    two qualifiers from the same pool against each other (a guaranteed rematch), as long as
    a swap exists that does not create a new same-pool collision.
    """
    seed_order = qualifier_seed_order(ranked_by_pool, advancement_count, snake_shuffle)
    size = next_power_of_2(len(seed_order))
    slots: list[Participant | None] = seed_slots(seed_order, size)
    if snake_shuffle:
        pool_of = {p.id: i for i, pool in enumerate(ranked_by_pool) for p in pool}
        rank_of = {p.id: rank for pool in ranked_by_pool for rank, p in enumerate(pool)}
        repair_first_round(slots, pool_of, rank_of)
    return slots


def repair_first_round(
    slots: list[Participant | None],
    pool_of: dict[Any, Any],
    rank_of: dict[Any, int],
) -> None:
    """Swap entrants (in place) so nobody opens against someone from their own pool.

    The weaker of the pair trades places with whoever finished nearest to them in another pool, so
    A1 v A2 and B1 v B2 become A1 v B2 and B1 v A2. A bye only changes hands between entrants who
    finished in the same place. Where no such swap exists, the rematch stands. ``pool_of`` and
    ``rank_of`` give each entrant's pool, and their place in it from 0, by id.
    """

    def same_pool(a: Participant | None, b: Participant | None) -> bool:
        return a is not None and b is not None and pool_of.get(a.id) == pool_of.get(b.id)

    for i in range(0, len(slots), 2):
        a, b = slots[i], slots[i + 1]
        if a is None or b is None or not same_pool(a, b):
            continue
        swaps: list[tuple[int, int]] = []  # (how far apart the two finished, slot)
        for j, candidate in enumerate(slots):
            if candidate is None or j in (i, i + 1):
                continue
            opponent = slots[j ^ 1]  # who b would meet instead
            distance = abs(rank_of[b.id] - rank_of[candidate.id])
            if same_pool(a, candidate) or same_pool(b, opponent) or (opponent is None and distance):
                continue
            swaps.append((distance, j))
        if swaps:
            _, j = min(swaps)
            slots[i + 1], slots[j] = slots[j], b
