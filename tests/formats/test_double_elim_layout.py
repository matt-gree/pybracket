"""Starting in the losers bracket, and choosing where winners bracket losers drop."""

from __future__ import annotations

import itertools
import random
from typing import Any

import pybracket as pb
import pytest
from pybracket import Bracket, BracketSide
from pybracket.formats.double_elim import unfold_byes
from pybracket.formats.drop_order import late_rematch_order

from tests.helpers import make_participants, simulate

# Where Challonge drops losers, read off real brackets: for each round that drops into players
# already in the losers bracket, the winners matches (from the top) in losers bracket order.
CHALLONGE = {
    16: [[4, 3, 2, 1], [1, 2], [1]],
    32: [[8, 7, 6, 5, 4, 3, 2, 1], [2, 1, 4, 3], [2, 1], [1]],
    64: [
        [16, 15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1],
        [4, 3, 2, 1, 8, 7, 6, 5],
        [3, 4, 1, 2],
        [1, 2],
        [1],
    ],
}


def _pair(m: pb.Match) -> frozenset[Any]:
    return frozenset((m.participant1_id, m.participant2_id))


def _meetings(b: Bracket, side: BracketSide, number: int) -> set[frozenset[Any]]:
    return {_pair(m) for m in b.matches if m.bracket_side is side and m.round_number == number}


def _drops(b: Bracket, skip: int) -> list[list[int]]:
    """Each drop round's order, read from the bracket's own pointers."""
    rounds = [r for r in b.rounds if r.bracket_side is BracketSide.WINNERS][skip:]
    by_id = {m.id: m for m in b.matches}
    out = []
    for r in rounds:
        targets = {by_id[mid].next_loser_match_id: n for n, mid in enumerate(r.match_ids, 1)}
        out.append([targets[t] for t in sorted(targets)])
    return out


def _play(b: Bracket, strength: dict[int, float]) -> tuple[Bracket, set[tuple[Any, ...]]]:
    """Play it out on fixed strengths. Returns it with every (winner, loser, side) that happened."""
    b = simulate(b, lambda _, m: max(_pair(m), key=lambda pid: strength[pid]))
    pb.check_invariants(b)
    return b, {(m.winner_id, m.loser_id, m.bracket_side) for m in b.matches if m.loser_id}


# --- Starting in the losers bracket --------------------------------------------------------


def test_losers_start_seats_the_lowest_seeds_in_losers() -> None:
    b = pb.generate_double_elim(make_participants(16), losers_start=8)
    pb.check_invariants(b)
    assert _meetings(b, BracketSide.WINNERS, 1) == {
        frozenset(p) for p in [(1, 8), (4, 5), (2, 7), (3, 6)]
    }
    assert _meetings(b, BracketSide.LOSERS, 1) == {
        frozenset(p) for p in [(9, 16), (12, 13), (10, 15), (11, 14)]
    }
    assert len(pb.get_ready_matches(b)) == 8


@pytest.mark.parametrize("winners,losers", [(4, 4), (8, 8), (8, 5), (6, 6), (16, 8), (11, 9)])
def test_copying_challonge_gives_a_double_size_bracket_after_round_one(
    winners: int, losers: int
) -> None:
    drops = "challonge"
    # The winners' half all wins round one, which leaves exactly this bracket.
    size = 2 * pb.next_power_of_2(winners)
    seeds = [*range(1, winners + 1), *range(size // 2 + 1, size // 2 + losers + 1)]
    for trial in range(10):
        strength = {n: random.Random(100 * trial + n).random() for n in seeds}
        # Seeds the byes stand in for, so both have the same players in the same places.
        full = pb.generate_double_elim(
            [pb.Participant(id=n, seed=n, name=str(n)) for n in range(1, size + 1)], drops=drops
        )
        first = [m for m in full.matches if m.bracket_side is BracketSide.WINNERS][: size // 2]
        for m in first:
            full = pb.report_result(full, m.id, min(_pair(m)))
        weak = {n: -n for n in range(1, size + 1) if n not in strength}  # lose to everyone real
        _, expected = _play(full, {**strength, **weak})
        expected = {e for e in expected if e[0] in strength and e[1] in strength} - {
            (m.participant1_id, m.participant2_id, m.bracket_side) for m in first
        }

        field = [pb.Participant(id=n, seed=n, name=str(n)) for n in seeds]
        ours, happened = _play(
            pb.generate_double_elim(field, losers_start=losers, drops=drops), strength
        )
        assert happened == expected
        assert pb.get_winner(ours).id == max(strength, key=lambda n: strength[n])  # type: ignore[union-attr]


def _expected(b: Bracket) -> dict[BracketSide, list[set[frozenset[int]]]]:
    """Who meets in each round when the better seed always wins."""
    b = pb.play_out(b, lambda one, two: one if one.seed < two.seed else two)
    return {
        side: [_meetings(b, side, r.number) for r in b.rounds if r.bracket_side is side]
        for side in (BracketSide.WINNERS, BracketSide.LOSERS)
    }


@pytest.mark.parametrize(
    "winners,losers,number,total",
    [
        (16, 8, 1, 33),  # 9 v 24 to 16 v 17
        (8, 4, 1, 17),  # 5 v 12 to 8 v 9
        (6, 6, 1, 17),  # 5 v 12, 6 v 11, and the two byes in winners leave 7 v 10 and 8 v 9
        (12, 12, 1, 33),
        (8, 8, 2, 17),  # 9 to 12 come through their first match, then 5 v 12 to 8 v 9
        (16, 16, 2, 33),
    ],
)
def test_losers_starters_meet_the_dropping_losers_best_against_worst(
    winners: int, losers: int, number: int, total: int
) -> None:
    b = pb.generate_double_elim(make_participants(winners + losers), losers_start=losers)
    met = _expected(b)[BracketSide.LOSERS][number - 1]
    assert {sum(pair) for pair in met} == {total}
    assert len(met) == pb.next_power_of_2(winners) // 2


def test_more_losers_starters_than_winners_play_extra_rounds() -> None:
    # NPSS 13: eight in winners, sixteen in losers.
    b = pb.generate_double_elim(make_participants(24), losers_start=16)
    counts = [len(r.match_ids) for r in b.rounds if r.bracket_side is BracketSide.LOSERS]
    assert counts == [8, 4, 4, 2, 2, 1, 1]
    assert _meetings(b, BracketSide.LOSERS, 1) == {frozenset((n, 33 - n)) for n in range(9, 17)}
    b = simulate(b)
    placed = [p.participant_id for p in pb.get_placements(b)]
    assert placed[:2] == [1, 2] and len(placed) == 24


@pytest.mark.parametrize("field", range(3, 34))
def test_every_losers_start_plays_out(field: int) -> None:
    for losers in range(1, field - 1):
        b = pb.generate_double_elim(make_participants(field), losers_start=losers)
        pb.check_invariants(b)
        rng = random.Random(field * 100 + losers)
        b = pb.play_out(b, lambda a, c, rng=rng: rng.choice((a, c)))
        pb.check_invariants(b)
        assert pb.is_complete(b)
        assert len(pb.get_placements(b)) == field
        out = {p.id: 0 for p in b.participants}
        for m in b.matches:
            if m.loser_id is not None:
                out[m.loser_id] += 1
        champion = pb.get_winner(b)
        assert champion is not None
        for p in b.participants:
            allowed = 1 if p.seed > field - losers else 2
            assert out[p.id] == allowed or p.id == champion.id and out[p.id] < allowed


def test_losers_start_survives_a_rebuild_storage_and_a_phase() -> None:
    b = pb.generate("double_elim", make_participants(12), losers_start=4, drops="challonge")
    assert pb.bracket_from_json(pb.bracket_to_json(b)) == b
    swapped = pb.reseed(b, [2, 1, *range(3, 13)])
    assert swapped.config["losers_start"] == 4 and swapped.config["drops"] == "challonge"
    assert len(pb.with_participants(b, make_participants(10)).participants) == 10

    t = pb.generate_tournament(
        make_participants(16),
        [
            pb.PhaseSpec("pools", "round_robin", groups=4),
            pb.PhaseSpec(
                "cut",
                "double_elim",
                config={"losers_start": 8},
                entrants=pb.Qualification(pb.top_of_each_group("pools", 4)),
            ),
        ],
    )
    t.phases[0].brackets = [pb.play_out(p) for p in t.phases[0].brackets]
    cut = pb.advance_phase(t, "cut").phases[1].brackets[0]
    pool = {p.id: i for i, g in enumerate(t.phases[0].brackets) for p in g.participants}
    place = {s.participant_id: s.rank for g in t.phases[0].brackets for s in pb.get_standings(g)}
    opening = [m for m in cut.matches if m.participant1_id and m.participant2_id]
    assert len(opening) == 8
    for m in opening:
        a, c = m.participant1_id, m.participant2_id
        assert pool[a] != pool[c]  # nobody opens against their own pool, on either side
        assert (place[a] <= 2) == (place[c] <= 2) == (m.bracket_side is BracketSide.WINNERS)


def test_losers_start_that_cannot_be() -> None:
    for losers in (-1, 7, 8):
        with pytest.raises(pb.ValidationError, match="losers_start"):
            pb.generate_double_elim(make_participants(8), losers_start=losers)
    with pytest.raises(pb.ValidationError, match="cannot be combined"):
        pb.generate_double_elim(make_participants(16), losers_start=8, survivors=4)


def test_nobody_can_join_a_losers_start_late() -> None:
    b = pb.generate_double_elim(make_participants(11), losers_start=5)
    with pytest.raises(pb.BracketStateError, match="with_participants"):
        pb.add_participant(b, pb.Participant(id=99, seed=99, name="Late"))


# --- Where losers drop ---------------------------------------------------------------------


@pytest.mark.parametrize("size", CHALLONGE)
def test_challonge_drops(size: int) -> None:
    b = pb.generate_double_elim(make_participants(size), drops="challonge")
    assert _drops(b, skip=1) == CHALLONGE[size]
    split = pb.generate_double_elim(
        make_participants(size), losers_start=size // 2, drops=CHALLONGE[size]
    )  # type: ignore[arg-type]
    if size > 16:
        assert _drops(split, skip=0) == CHALLONGE[size]


def test_a_drop_order_can_be_spelled_out() -> None:
    b = pb.generate_double_elim(make_participants(8), drops=[[2, 1]])
    assert _drops(b, skip=1) == [[2, 1], [1]]
    assert _drops(pb.generate_double_elim(make_participants(8), drops=["natural"]), 1)[0] == [1, 2]
    assert pb.bracket_from_json(pb.bracket_to_json(b)) == b
    pb.check_invariants(simulate(b))


@pytest.mark.parametrize(
    "drops,message",
    [
        ("sideways", "must be 'late_rematch_order'"),
        (["natural"] * 5, "needs 3 orderings"),
        ([[1, 1, 2, 3], "natural"], "1 to 4 once each"),
        (["sideways", "natural"], "not an ordering"),
    ],
)
def test_drops_that_do_not_fit(drops: Any, message: str) -> None:
    with pytest.raises(pb.ValidationError, match=message):
        pb.generate_double_elim(make_participants(16), drops=drops)


@pytest.mark.parametrize(
    "size,shuffles",
    [
        (8, [1, 0]),
        (16, [2, 0, 0]),
        (32, [4, 1, 1, 0]),
        (64, [8, 2, 3, 0, 0]),
        (128, [16, 4, 6, 0, 1, 0]),
    ],
)
def test_the_default_layout(size: int, shuffles: list[int]) -> None:
    orders = [[(m ^ s) + 1 for m in range(size // 4 >> i)] for i, s in enumerate(shuffles)]
    assert _drops(pb.generate_double_elim(make_participants(size)), 1) == orders


# --- Late-rematch order -------------------------------------------------------------------


def _first_rematch(b: Bracket) -> int:
    """The first losers round that could pair two players who met in winners, from the pointers."""
    by_id = {m.id: m for m in b.matches}

    def losers_path(match_id: int | None) -> list[int]:
        path = []
        while match_id is not None and by_id[match_id].bracket_side is BracketSide.LOSERS:
            path.append(match_id)
            match_id = by_id[match_id].next_winner_match_id
        return path

    first = 99
    for m in b.matches:
        if m.bracket_side is not BracketSide.WINNERS or m.next_loser_match_id is None:
            continue
        beaten = losers_path(m.next_loser_match_id)
        later = m.next_winner_match_id
        while later is not None and by_id[later].bracket_side is BracketSide.WINNERS:
            shared = [i for i in losers_path(by_id[later].next_loser_match_id) if i in beaten]
            if shared:
                first = min(first, by_id[shared[0]].round_number)
            later = by_id[later].next_winner_match_id
    return first


def _wins_needed(b: Bracket) -> dict[int, set[int]]:
    """For each winners round, how many losers matches its losers may have to win."""
    by_id = {m.id: m for m in b.matches}
    out: dict[int, set[int]] = {}
    for m in b.matches:
        if m.bracket_side is BracketSide.WINNERS and m.next_loser_match_id is not None:
            at, wins = by_id[m.next_loser_match_id], 1
            while by_id[at.next_winner_match_id].bracket_side is BracketSide.LOSERS:
                at, wins = by_id[at.next_winner_match_id], wins + 1
            out.setdefault(m.round_number, set()).add(wins)
    return out


@pytest.mark.parametrize("size,limit", [(8, 3), (16, 4), (32, 5), (64, 7), (128, 8), (256, 9)])
def test_the_first_rematch_comes_as_late_as_it_can(size: int, limit: int) -> None:
    # The limit holds for every order: once R // 2 + 1 passes the matches in losers round R.
    k = size.bit_length() - 1
    assert limit == next(
        r for r in range(1, 2 * k) if r // 2 + 1 > 2 ** max(k - 1 - (r + 1) // 2, 0)
    )
    assert _first_rematch(pb.generate_double_elim(make_participants(size))) == limit


def test_repeating_challonges_pattern_falls_short_past_128() -> None:
    assert _first_rematch(pb.generate_double_elim(make_participants(256), drops="challonge")) == 8


@pytest.mark.parametrize("size", range(9, 17))
def test_no_order_does_better_with_byes(size: int) -> None:
    field = make_participants(size)
    ours = _first_rematch(pb.generate_double_elim(field))
    for one in itertools.permutations([1, 2, 3, 4]):
        for two in ([1, 2], [2, 1]):
            other = pb.generate_double_elim(field, drops=[[*one], two])
            assert _first_rematch(other) <= ours


def test_double_byes_get_an_even_losers_bracket() -> None:
    field = make_participants(16)
    byes = {1: 2, **dict.fromkeys(range(2, 15), 1)}
    ours = pb.generate_double_elim(field, bye_rounds=byes)
    plain = pb.generate_double_elim(field, bye_rounds=byes, drops="challonge")
    gap = [max(max(w) - min(w) for w in _wins_needed(b).values()) for b in (ours, plain)]
    assert gap == [0, 2]


@pytest.mark.parametrize("size", range(6, 33))
def test_double_byes_never_cost_a_later_rematch(size: int) -> None:
    for profile in pb.allowable_bye_options(size, max_bye_level=2):
        levels = [n for n in sorted(profile.counts, reverse=True) for _ in range(profile.counts[n])]
        if 2 not in levels:
            continue
        byes = dict(enumerate(levels, 1))
        field = make_participants(size)
        raw = {"bye_rounds": byes, "compact": False}
        ours = pb.generate_double_elim(field, **raw)
        plain = pb.generate_double_elim(field, drops=late_rematch_order(profile.rounds - 1), **raw)
        pb.check_invariants(ours)
        assert _first_rematch(ours) >= _first_rematch(plain)
        gaps = [
            max(
                max(w) - min(w)
                for w in _wins_needed(
                    pb.generate_double_elim(field, bye_rounds=byes, drops=drops)
                ).values()
            )
            for drops in (None, late_rematch_order(profile.rounds - 1))
        ]
        assert gaps[0] <= gaps[1]


@pytest.mark.parametrize("size", [5, 6, 9, 14])
@pytest.mark.parametrize("played", [0, 2])
def test_latecomers_do_not_move_where_anybody_drops(size: int, played: int) -> None:
    # Filling a double bye changes its shape, so an order worked out afresh could differ.
    for profile in pb.allowable_bye_options(size, max_bye_level=2):
        levels = [n for n in sorted(profile.counts, reverse=True) for _ in range(profile.counts[n])]
        if 2 not in levels:
            continue
        byes = dict(enumerate(levels, 1))
        b = pb.generate_double_elim(make_participants(size), bye_rounds=byes)
        order = b.config["drop_order"]
        for _ in range(played):
            m = pb.get_ready_matches(b)[0]
            b = pb.report_result(b, m.id, m.participant1_id)
        joined = 0
        for new in (101, 102, 103):
            try:
                b = pb.add_participant(b, pb.Participant(id=new, seed=new, name=str(new)))
            except pb.BracketStateError:
                break
            joined += 1
            pb.check_invariants(b)
            assert _drops(unfold_byes(b), skip=1) == order
        assert joined
        pb.check_invariants(pb.play_out(b))
