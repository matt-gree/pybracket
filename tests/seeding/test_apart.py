from __future__ import annotations

import itertools
import random
from typing import Any

import pybracket as pb
import pytest
from pybracket import BracketSide
from pybracket.seeding.apart import _entries, _rounds_to_go, keep_apart, meeting_odds

from tests.helpers import make_participants


def _build(size: int, config: dict[str, Any]) -> pb.Bracket:
    options = dict(config)
    return pb.generate(options.pop("format", "double_elim"), make_participants(size), **options)


def _pools(pools: int, through: int) -> tuple[dict[int, int], dict[int, int]]:
    """Pool and place of each seed: A1, B1, C1, then A2, B2, C2, and so on."""
    seeds = range(pools * through)
    return {s + 1: s % pools for s in seeds}, {s + 1: s // pools for s in seeds}


def _rematches(b: pb.Bracket, seats: list[int], pool_of: dict[int, int]) -> float:
    odds = meeting_odds(b)
    return sum(
        odds(i + 1, j + 1)
        for i, j in itertools.combinations(range(len(seats)), 2)
        if pool_of[seats[i]] == pool_of[seats[j]]
    )


@pytest.mark.parametrize(
    "size,config",
    [
        (8, {}),
        (8, {"format": "single_elim"}),
        (6, {}),
        (7, {"format": "single_elim"}),
        (9, {"losers_start": 4}),
        (8, {"bye_rounds": {1: 2, 2: 2, 3: 1, 4: 1}}),
    ],
)
def test_meeting_odds_match_every_way_the_bracket_can_go(size: int, config: dict[str, Any]) -> None:
    start = _build(size, config)
    odds = meeting_odds(start)
    chance: dict[frozenset[int], float] = {}

    def play(b: pb.Bracket, share: float, met: frozenset[frozenset[int]]) -> None:
        ready = [
            m for m in pb.get_ready_matches(b) if m.bracket_side is not BracketSide.GRAND_FINAL
        ]
        if not ready:
            for pair in met:
                chance[pair] = chance.get(pair, 0) + share
            return
        m = ready[0]
        pair = frozenset((m.participant1_id, m.participant2_id))
        for winner in pair:
            play(pb.report_result(b, m.id, winner), share / 2, met | {pair})

    if size <= 7:
        play(start, 1.0, frozenset())
    else:  # too many ways to try them all
        rng, tries = random.Random(1), 3000
        for _ in range(tries):
            b, met = start, set()
            while ready := [
                m for m in pb.get_ready_matches(b) if m.bracket_side is not BracketSide.GRAND_FINAL
            ]:
                m = ready[0]
                met.add(frozenset((m.participant1_id, m.participant2_id)))
                b = pb.report_result(b, m.id, rng.choice((m.participant1_id, m.participant2_id)))
            for pair in met:
                chance[pair] = chance.get(pair, 0) + 1 / tries
    for i, j in itertools.combinations(range(1, size + 1), 2):
        within = 1e-9 if size <= 7 else 0.05
        assert (
            odds(i, j) == odds(j, i) == pytest.approx(chance.get(frozenset((i, j)), 0), abs=within)
        )


@pytest.mark.parametrize(
    "pools,through,config",
    [
        (4, 2, {}),
        (4, 3, {}),
        (4, 4, {}),
        (5, 2, {}),
        (3, 4, {}),
        (4, 4, {"format": "single_elim"}),
        (4, 4, {"losers_start": 8}),
        (4, 3, {"losers_start": 4}),
    ],
)
def test_no_trade_between_level_players_would_do_better(
    pools: int, through: int, config: dict[str, Any]
) -> None:
    b = _build(pools * through, config)
    pool_of, place_of = _pools(pools, through)
    ours = keep_apart(b, pool_of, place_of)
    seeds = list(range(1, pools * through + 1))
    assert sorted(ours) == seeds
    assert [place_of[pid] for pid in ours] == [place_of[s] for s in seeds]
    byes = {
        pid
        for m in b.matches
        if m.status is pb.MatchStatus.BYE
        for pid in (m.participant1_id, m.participant2_id)
    }
    openers = [
        {m.participant1_id, m.participant2_id}
        for m in b.matches
        if m.participant1_id is not None and m.participant2_id is not None
    ]

    def opening(order: list[int]) -> int:
        return sum(len({pool_of[order[s - 1]] for s in pair}) == 1 for pair in openers)

    least = opening(ours), round(_rematches(b, ours, pool_of), 9)
    entries, to_go = _entries(b), _rounds_to_go(b)
    first_loser = len(seeds) - config.get("losers_start", 0)
    for i, j in itertools.combinations(range(len(seeds)), 2):
        level = (
            place_of[ours[i]] == place_of[ours[j]]
            and (i < first_loser) == (j < first_loser)
            and to_go[entries[i + 1].id] == to_go[entries[j + 1].id]
        )
        if level and not byes:
            traded = ours.copy()
            traded[i], traded[j] = ours[j], ours[i]
            assert (opening(traded), round(_rematches(b, traded, pool_of), 9)) >= least


@pytest.mark.parametrize(
    "pools,through,config",
    [
        (2, 4, {}),
        (2, 8, {}),
        (3, 2, {}),
        (3, 4, {}),
        (3, 4, {"losers_start": 6}),
        (4, 2, {}),
        (4, 3, {}),
        (4, 3, {"format": "single_elim"}),
    ],
)
def test_no_draw_does_better(pools: int, through: int, config: dict[str, Any]) -> None:
    """Every way to seat each finishing place, for the fewest rematches and then the least moved."""
    b = _build(pools * through, config)
    odds, entries, to_go = meeting_odds(b), _entries(b), _rounds_to_go(b)

    def level(seed: int) -> tuple[Any, int]:
        return entries[seed].bracket_side, to_go[entries[seed].id]

    def weigh(one: int, two: int) -> float:
        return 1000 if odds(one, two) == 1 else odds(one, two)

    def cost(columns: list[tuple[int, ...]]) -> tuple[float, int]:
        """``columns`` has the seeds that each pool's players get, for each place."""
        met = sum(
            weigh(one[p], two[p])
            for one, two in itertools.combinations(columns, 2)
            for p in range(pools)
        )
        return round(met, 9), sum(
            (seed - (place * pools + p + 1)) ** 2
            for place, column in enumerate(columns)
            for p, seed in enumerate(column)
        )

    allowed = [
        [
            seats
            for seats in itertools.permutations(own)
            if all(level(seat) == level(seed) for seat, seed in zip(seats, own, strict=True))
        ]
        for own in (range(p * pools + 1, (p + 1) * pools + 1) for p in range(through))
    ]
    ours = keep_apart(b, *_pools(pools, through))
    seat_of = {pid: seat for seat, pid in enumerate(ours, 1)}
    drawn = [
        tuple(seat_of[place * pools + p + 1] for p in range(pools)) for place in range(through)
    ]
    assert cost(drawn) == min(cost(list(columns)) for columns in itertools.product(*allowed))


@pytest.mark.parametrize("sends", [(4, 3, 3), (4, 4, 3), (5, 4, 4), (3, 2, 2, 2), (4, 3, 3, 3, 3)])
def test_uneven_pools_never_open_against_each_other(sends: tuple[int, ...]) -> None:
    # The only fourth place has nobody to trade with, so the others make room.
    field = [
        (place, pool) for place in range(max(sends)) for pool, n in enumerate(sends) if n > place
    ]
    b = _build(len(field), {})
    pool_of = {s: pool for s, (_, pool) in enumerate(field, 1)}
    ours = keep_apart(b, pool_of, {s: place for s, (place, _) in enumerate(field, 1)})
    for m in b.matches:
        if m.participant1_id is not None and m.participant2_id is not None:
            assert pool_of[ours[m.participant1_id - 1]] != pool_of[ours[m.participant2_id - 1]]


def test_best_thirds_are_seated_once_every_pool_is_done() -> None:
    take = pb.top_of_each_group("pools", 2) + pb.best_of_place("pools", 3, 4)
    for seed in range(30):
        rng = random.Random(seed)
        t = pb.generate_tournament(
            make_participants(24),
            [
                pb.PhaseSpec("pools", "round_robin", groups=6),
                pb.PhaseSpec("cut", "double_elim", entrants=pb.Qualification(take)),
            ],
        )
        strength = {p.id: rng.random() for p in t.participants}
        t = pb.advance_phase(t, "cut", early=True)
        pool_of = {p.id: i for i, b in enumerate(t.phases[0].brackets) for p in b.participants}
        seated: dict[int, Any] = {}
        for i in rng.sample(range(6), 6):
            pool = t.phases[0].brackets[i]
            t.phases[0].brackets[i] = pb.play_out(
                pool, lambda a, b, s=strength: a if s[a.id] > s[b.id] else b
            )
            t = pb.fill_phase(t, "cut", ties="seed")
            cut = t.phases[1].brackets[0]
            now = {p.seed: p.id for p in cut.participants if p.id > 0}
            assert seated.items() <= now.items()  # nobody already seated has moved
            seated = now
            if ready := pb.get_ready_matches(cut):  # guaranteed places play on meanwhile
                t.phases[1].brackets[0] = pb.report_result(
                    cut, ready[0].id, ready[0].participant1_id
                )
        cut = t.phases[1].brackets[0]
        assert len(seated) == 16
        pb.check_invariants(cut)
        for m in cut.matches:
            if m.round_number == 1 and m.bracket_side is BracketSide.WINNERS:
                assert pool_of[m.participant1_id] != pool_of[m.participant2_id]


def _cut(pools: int, through: int, config: dict[str, Any]) -> tuple[pb.Bracket, dict[int, int]]:
    options = dict(config)
    t = pb.generate_tournament(
        make_participants(pools * (through + 1)),
        [
            pb.PhaseSpec("pools", "round_robin", groups=pools),
            pb.PhaseSpec(
                "cut",
                options.pop("format", "double_elim"),
                config=options,
                entrants=pb.Qualification(pb.top_of_each_group("pools", through)),
            ),
        ],
    )
    first = t.phases[0]
    first.brackets = [pb.play_out(b) for b in first.brackets]
    pool_of = {p.id: i for i, b in enumerate(first.brackets) for p in b.participants}
    return pb.advance_phase(t, "cut").phases[1].brackets[0], pool_of


@pytest.mark.parametrize("pools", range(2, 9))
@pytest.mark.parametrize("through", [2, 3, 4])
def test_nobody_opens_against_a_pool_mate(pools: int, through: int) -> None:
    configs: list[dict[str, Any]] = [{}, {"format": "single_elim"}]
    configs += [{"losers_start": pools * k} for k in range(1, through) if pools * (through - k) > 2]
    for config in configs:
        b, pool_of = _cut(pools, through, config)
        pb.check_invariants(b)
        for m in b.matches:
            if m.participant1_id is not None and m.participant2_id is not None:
                assert pool_of[m.participant1_id] != pool_of[m.participant2_id], config


def test_sixteen_from_four_pools_put_rematches_off() -> None:
    # Rotating every second place, and checking only the first round, used to leave 5.4 to expect.
    b, pool_of = _cut(4, 4, {})
    seats = [p.id for p in sorted(b.participants, key=lambda p: p.seed)]
    plain = pb.generate_double_elim(make_participants(16))
    assert _rematches(plain, seats, pool_of) < 3


def test_the_draft_says_who_moved() -> None:
    t = pb.generate_tournament(
        make_participants(8),
        [
            pb.PhaseSpec("pools", "round_robin", groups=2),
            pb.PhaseSpec("cut", "single_elim", entrants=pb.Qualification(pb.top("pools", 4))),
        ],
    )
    t.phases[0].brackets = [pb.play_out(b) for b in t.phases[0].brackets]
    t = pb.advance_phase(t, "cut")
    [drafted] = [e for e in t.events if e.op == "draft_phase"]
    moved = drafted.data["kept_apart"]
    assert sorted(seed for _, seed in moved) == [3, 4]
