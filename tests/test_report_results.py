"""``report_results`` is ``report_result`` in a loop, only cheaper."""

from __future__ import annotations

import random
from typing import Any

import pybracket as pb
import pytest
from pybracket import Audit, Bracket, MatchResult

from tests.helpers import make_participants


def _play_one_by_one(b: Bracket, rng: random.Random) -> tuple[Bracket, list[MatchResult]]:
    log: list[MatchResult] = []
    while ready := pb.get_ready_matches(b):
        m = rng.choice(ready)
        r = MatchResult(
            m.id,
            rng.choice((m.participant1_id, m.participant2_id)),
            rng.choice((pb.AdvancementType.RESULT, pb.AdvancementType.FORFEIT)),
            metadata={"game": len(log)},
            stats={"runs": (rng.randint(0, 9), rng.randint(0, 9))},
            audit=Audit(by=len(log)),
        )
        log.append(r)
        b = pb.report_result(
            b, r.match_id, r.winner_id, r.advancement_type, r.metadata, r.stats, r.audit
        )
    return b, log


@pytest.mark.parametrize(
    "build",
    [
        lambda n: pb.generate_single_elim(make_participants(n), third_place_match=True),
        lambda n: pb.generate_double_elim(make_participants(n)),
        lambda n: pb.generate_round_robin(make_participants(n)),
        lambda n: pb.generate_league(make_participants(n), divisions=2),
        lambda n: pb.generate_gauntlet(make_participants(n), style="single"),
        lambda n: pb.generate_swiss(make_participants(n), rounds=3),
    ],
)
@pytest.mark.parametrize("n", [6, 11, 16])
def test_same_bracket_and_history_as_one_at_a_time(build: Any, n: int) -> None:
    for seed in range(5):
        start = build(n)
        one_by_one, log = _play_one_by_one(start, random.Random(seed))
        assert pb.report_results(start, log) == one_by_one
        pb.check_invariants(one_by_one)


def test_a_refused_result_applies_none_of_them() -> None:
    b = pb.generate_single_elim(make_participants(4))
    before = pb.bracket_to_dict(b)
    first = pb.get_ready_matches(b)[0]
    good = MatchResult(first.id, first.participant1_id)
    with pytest.raises(pb.BracketStateError):
        pb.report_results(b, [good, good])
    assert pb.bracket_to_dict(b) == before


def test_no_results_changes_nothing() -> None:
    b = pb.generate_single_elim(make_participants(4))
    assert pb.report_results(b, []) == b
