"""A bracket after a Swiss phase puts rematches off, by trades between equal records only."""

from __future__ import annotations

import itertools
import math
import random
from typing import Any

import pybracket as pb
import pytest
from pybracket.seeding.apart import meeting_odds, seat_by_record

from tests.helpers import make_participants


def _swiss(n: int, seed: int, **config: Any) -> pb.Bracket:
    rng = random.Random(seed)
    b = pb.generate_swiss(make_participants(n), **config)
    for r in range(b.config["rounds"]):
        b = pb.advance_swiss_round(b) if r else b
        for m in pb.get_ready_matches(b):
            a, c = m.participant1_id, m.participant2_id
            chance = 1 / (1 + math.exp((a - c) * 4 / n))
            b = pb.report_result(b, m.id, a if rng.random() < chance else c)
    return b


def _event(n: int, through: int, seeding: str = "snake", **config: Any) -> pb.Tournament:
    cut = pb.Qualification(pb.top("swiss", through), seeding=seeding)
    return pb.generate_tournament(
        make_participants(n),
        [
            pb.PhaseSpec("swiss", "swiss"),
            pb.PhaseSpec("cut", config.pop("format", "single_elim"), entrants=cut, config=config),
        ],
    )


def _met(b: pb.Bracket) -> set[frozenset[int]]:
    return {
        frozenset((m.participant1_id, m.participant2_id))
        for m in b.matches
        if m.participant2_id is not None
    }


def _seeds(b: pb.Bracket) -> list[int]:
    return [p.id for p in sorted(b.participants, key=lambda p: p.seed)]


def _openers(b: pb.Bracket) -> list[frozenset[int]]:
    return [frozenset((m.participant1_id, m.participant2_id)) for m in pb.get_ready_matches(b)]


def _records(b: pb.Bracket) -> dict[int, tuple[int, int]]:
    return {s.participant_id: (s.wins, s.losses) for s in pb.get_standings(b)}


@pytest.mark.parametrize(
    "n,through,fewer,config",
    [
        (24, 8, 4, {}),
        (25, 8, 4, {"format": "double_elim"}),
        (24, 6, 4, {}),
        (33, 12, 4, {"format": "double_elim"}),
        # Nobody trades a start in the winners bracket, which leaves fewer trades to make.
        (32, 8, 2, {"format": "double_elim", "losers_start": 4}),
    ],
)
def test_rematches_are_put_off_by_trades_within_a_record(
    n: int, through: int, fewer: int, config: dict[str, Any]
) -> None:
    plain_total = ours_total = 0
    for seed in range(12):
        swiss = _swiss(n, seed)
        met, record = _met(swiss), _records(swiss)
        cuts = []
        for seeding in ("rank", "snake"):
            t = _event(n, through, seeding, **config)
            t.phases[0].brackets = [swiss]
            b = pb.advance_phase(t, "cut", ties="seed").phases[1].brackets[0]
            pb.check_invariants(b)
            cuts.append(b)
        plain, ours = cuts
        assert [record[p] for p in _seeds(plain)] == [record[p] for p in _seeds(ours)]
        before, after = (sum(pair in met for pair in _openers(b)) for b in cuts)
        assert after <= before
        plain_total, ours_total = plain_total + before, ours_total + after
        # A bye goes to somebody else only to stop an opening rematch.
        byes = [set(_seeds(b)) - set().union(*_openers(b)) for b in cuts]
        assert byes[0] == byes[1] or after < before
    assert ours_total * fewer <= plain_total


@pytest.mark.parametrize("fmt", ["single_elim", "double_elim"])
def test_no_other_seating_is_better(fmt: str) -> None:
    b = pb.generate(fmt, make_participants(8))
    odds = meeting_odds(b)
    seats = range(1, 9)
    record = {1: 5, 2: 4, 3: 4, 4: 4, 5: 3, 6: 3, 7: 3, 8: 3}
    for seed in range(40):
        rng = random.Random(seed)
        met = {frozenset(p) for p in itertools.combinations(seats, 2) if rng.random() < 0.45}

        def cost(sits: dict[int, int], met: set[frozenset[int]] = met) -> tuple[float, int]:
            again = [
                odds(a, c)
                for a, c in itertools.combinations(seats, 2)
                if frozenset((sits[a], sits[c])) in met
            ]
            moved = sum((seat - pid) ** 2 for seat, pid in sits.items())
            return sum(64 if x == 1 else x for x in again), moved

        sits = seat_by_record(b, {s: s for s in seats}, met, record)
        assert all(record[seat] == record[pid] for seat, pid in sits.items())
        best = min(
            cost({1: 1, **dict(zip((2, 3, 4), mid, strict=False)), **dict(zip((5, 6, 7, 8), low, strict=False))})
            for mid in itertools.permutations((2, 3, 4))
            for low in itertools.permutations((5, 6, 7, 8))
        )
        assert cost(sits) == best


def test_opening_the_bracket_early_gives_the_same_draw() -> None:
    for seed in range(6):
        t = _event(24, 8, format="double_elim")
        early = pb.advance_phase(t, "cut", early=True)
        swiss = _swiss(24, seed)
        early.phases[0].brackets = [swiss]
        t.phases[0].brackets = [swiss]
        if pb.cutoff_ties(t, "cut"):
            continue
        waited = pb.advance_phase(t, "cut")
        filled = pb.fill_phase(early, "cut")
        assert _seeds(filled.phases[1].brackets[0]) == _seeds(waited.phases[1].brackets[0])


def test_the_draft_says_who_moved_and_can_be_overruled() -> None:
    swiss = _swiss(24, 0)
    t = _event(24, 8)
    t.phases[0].brackets = [swiss]
    ranked = [s.participant_id for s in pb.get_standings(swiss)][:8]
    drafted = pb.draft_phase(t, "cut", ties="seed")
    seeds = _seeds(drafted.phases[1].brackets[0])
    assert seeds != ranked
    [event] = [e for e in drafted.events if e.op == "draft_phase"]
    assert event.data["kept_apart"] == [
        [pid, seed] for seed, pid in enumerate(ranked, 1) if seeds[seed - 1] != pid
    ]
    by_hand = pb.draft_phase(t, "cut", ranked)
    assert _seeds(by_hand.phases[1].brackets[0]) == ranked


def test_a_forfeit_in_the_swiss_is_not_a_meeting() -> None:
    t = _event(4, 4)
    b = pb.generate_swiss(make_participants(4), rounds=1)
    for m in b.matches:
        b = pb.report_result(b, m.id, m.participant1_id, "forfeit")
    t.phases[0].brackets = [b]
    cut = pb.advance_phase(t, "cut", ties="seed").phases[1].brackets[0]
    assert _seeds(cut) == [s.participant_id for s in pb.get_standings(b)]
