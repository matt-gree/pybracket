from __future__ import annotations

import pybracket as pb
import pytest
from pybracket.seeding.pool_seeding import (
    pool_sizes,
    qualifier_seed_order,
    qualifier_slot_order,
    repair_first_round,
    snake_pool_assignment,
)

from tests.helpers import make_participants


def _repair(slots: list, ranked_by_pool: list) -> None:
    repair_first_round(
        slots,
        {p.id: i for i, pool in enumerate(ranked_by_pool) for p in pool},
        {p.id: rank for pool in ranked_by_pool for rank, p in enumerate(pool)},
    )


@pytest.mark.parametrize(
    "n,pools,expected",
    [
        (8, 2, [4, 4]),
        (8, 4, [2, 2, 2, 2]),
        (10, 4, [3, 3, 2, 2]),
        (7, 2, [4, 3]),
    ],
)
def test_pool_sizes(n: int, pools: int, expected: list[int]) -> None:
    assert pool_sizes(n, pools) == expected


def test_snake_assignment() -> None:
    pools = snake_pool_assignment(make_participants(8), 4)
    seeds = [[p.seed for p in pool] for pool in pools]
    # 1->A, 2->B, 3->C, 4->D, 5->D, 6->C, 7->B, 8->A
    assert seeds == [[1, 8], [2, 7], [3, 6], [4, 5]]


def test_qualifier_seed_order_winners_first() -> None:
    participants = make_participants(8)
    pools = snake_pool_assignment(participants, 4)
    # Pool winners (rank 0) are the lowest seed in each pool.
    ranked = [sorted(pool, key=lambda p: p.seed) for pool in pools]
    order = qualifier_seed_order(ranked, advancement_count=2, snake_shuffle=False)
    # First four are the four pool winners.
    assert [p.seed for p in order[:4]] == [1, 2, 3, 4]


def test_qualifier_slot_order_no_same_pool_round_one() -> None:
    participants = make_participants(16)
    pools = snake_pool_assignment(participants, 4)
    ranked = [sorted(pool, key=lambda p: p.seed) for pool in pools]
    pool_of = {p.id: i for i, pool in enumerate(pools) for p in pool}
    slots = qualifier_slot_order(ranked, advancement_count=2, snake_shuffle=True)
    for i in range(0, len(slots), 2):
        a, b = slots[i], slots[i + 1]
        if a is not None and b is not None:
            assert pool_of[a.id] != pool_of[b.id]


def test_repair_first_round_breaks_up_same_pool_collision() -> None:
    # Directly exercise the rematch-avoidance swap: slots[0] and slots[1] are both from
    # pool 0, which is a guaranteed first-round rematch the repair pass must break up.
    p = make_participants(6)
    ranked_by_pool = [[p[0], p[1]], [p[2], p[3]], [p[4], p[5]]]
    pool_of = {part.id: i for i, pool in enumerate(ranked_by_pool) for part in pool}
    slots = [p[0], p[1], p[2], p[4], p[3], p[5]]  # match (p0, p1) is a pool-0 collision
    _repair(slots, ranked_by_pool)
    for i in range(0, len(slots), 2):
        a, b = slots[i], slots[i + 1]
        if a is not None and b is not None:
            assert pool_of[a.id] != pool_of[b.id]
    # No participant was lost or duplicated by the swap.
    assert {s.id for s in slots if s is not None} == {part.id for part in p}


# --- same-pool avoidance across source counts ----------------------------------------------
#
# start.gg's Apr 2026 notes carry a "same pool avoidance" fix. The pre-existing tests here only
# exercised 3 and 4 pools, where a candidate whose partner sits in some *third* pool is usually
# available. With exactly two pools every candidate's own match is same-pool too, which used to
# make the repair reject every candidate and give up — the collision it exists to fix.


def _pool_of(ranked_by_pool: list[list]) -> dict:
    return {p.id: i for i, pool in enumerate(ranked_by_pool) for p in pool}


def _assert_no_same_pool(slots: list, ranked_by_pool: list[list]) -> None:
    pool_of = _pool_of(ranked_by_pool)
    for i in range(0, len(slots), 2):
        a, b = slots[i], slots[i + 1]
        if a is not None and b is not None:
            assert pool_of[a.id] != pool_of[b.id], (
                f"slots {i}/{i + 1} are both from pool {pool_of[a.id]}"
            )


def test_repair_first_round_fixes_a_two_pool_field() -> None:
    """Two pools, every match same-pool: the worst case, and the one that regressed."""
    p = make_participants(4)
    ranked_by_pool = [[p[0], p[1]], [p[2], p[3]]]
    slots = [p[0], p[1], p[2], p[3]]  # (A1,A2) and (B1,B2) — both collisions
    _repair(slots, ranked_by_pool)
    _assert_no_same_pool(slots, ranked_by_pool)
    assert {s.id for s in slots if s is not None} == {part.id for part in p}


def test_repair_first_round_fixes_a_larger_two_pool_field() -> None:
    p = make_participants(8)
    ranked_by_pool = [p[:4], p[4:]]
    slots = [p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7]]  # all four matches same-pool
    _repair(slots, ranked_by_pool)
    _assert_no_same_pool(slots, ranked_by_pool)
    assert {s.id for s in slots if s is not None} == {part.id for part in p}


@pytest.mark.parametrize("pools", [2, 3, 4])
def test_qualifier_slot_order_avoids_same_pool_for_any_pool_count(pools: int) -> None:
    participants = make_participants(4 * pools)
    assignment = snake_pool_assignment(participants, pools)
    ranked = [sorted(pool, key=lambda p: p.seed) for pool in assignment]
    slots = qualifier_slot_order(ranked, advancement_count=2, snake_shuffle=True)
    _assert_no_same_pool(slots, ranked)


def test_repair_first_round_handles_ragged_pools() -> None:
    """Uneven pools: a bye (None) sits opposite someone, and must not block the repair."""
    p = make_participants(6)
    ranked_by_pool = [[p[0], p[1], p[2]], [p[3], p[4], p[5]]]
    slots = [p[0], p[1], p[2], None, p[3], p[4], p[5], None]
    _repair(slots, ranked_by_pool)
    _assert_no_same_pool(slots, ranked_by_pool)
    assert {s.id for s in slots if s is not None} == {part.id for part in p}


def test_repair_first_round_leaves_a_clean_draw_alone() -> None:
    p = make_participants(4)
    ranked_by_pool = [[p[0], p[1]], [p[2], p[3]]]
    slots = [p[0], p[2], p[1], p[3]]  # already fully cross-pool
    _repair(slots, ranked_by_pool)
    assert slots == [p[0], p[2], p[1], p[3]]


def _first_round(groups: int, advance: int, per_pool: int) -> list[tuple[str | None, str | None]]:
    """First-round pairs as pool letter + finish ("A1"), better seeds winning every pool match."""
    t = pb.generate_tournament(make_participants(groups * per_pool), [
        pb.PhaseSpec("pools", "round_robin", groups=groups),
        pb.PhaseSpec("cut", "single_elim",
                     entrants=pb.Qualification(pb.top_of_each_group("pools", advance))),
    ])
    pools = t.phases[0]
    pools.brackets = [pb.play_out(b) for b in pools.brackets]
    label = {s.participant_id: f"{'ABCDEFGH'[i]}{rank}"
             for i, b in enumerate(pools.brackets)
             for rank, s in enumerate(pb.get_standings(b), start=1)}
    cut = pb.advance_phase(t, "cut").phases[1].brackets[0]
    return [(label.get(m.participant1_id), label.get(m.participant2_id))
            for m in cut.matches if m.round_number == 1]


class TestPoolsIntoABracket:
    def test_two_pools_of_two_cross_over(self) -> None:
        assert _first_round(2, 2, 4) == [("A1", "B2"), ("B1", "A2")]

    def test_the_byes_go_to_the_pool_winners(self) -> None:
        assert _first_round(2, 3, 4) == [("A1", None), ("B2", "A3"), ("B1", None), ("A2", "B3")]

    @pytest.mark.parametrize("groups", [2, 3, 4, 5, 6, 8])
    @pytest.mark.parametrize("advance", [1, 2, 3, 4])
    def test_no_rematch_and_no_reward_for_finishing_lower(self, groups: int, advance: int) -> None:
        pairs = _first_round(groups, advance, 5)
        real = [(a, b) for a, b in pairs if a and b]
        assert all(a[0] != b[0] for a, b in real)
        byes = [int((a or b)[1]) for a, b in pairs if not (a and b)]
        playing = [int(x[1]) for pair in real for x in pair]
        assert max(byes, default=0) <= min(playing, default=9)
        if advance > 1:
            assert not any(a[1] == b[1] == "1" for a, b in real)
