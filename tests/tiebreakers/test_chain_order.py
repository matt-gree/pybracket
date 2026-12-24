"""The chain is applied in the order given, relational tiebreakers included."""

from __future__ import annotations

import pybracket as pb
from pybracket import AccumulatedTiebreaker, HeadToHeadTiebreaker, MiniLeagueTiebreaker

from tests.helpers import make_participants

RUNS = AccumulatedTiebreaker("runs")


def _table(chain: list[pb.Tiebreaker]) -> list[tuple[int, int]]:
    # 1 beats 2 but by less than 2 beats everyone else, and 3 beats 1: two wins each for 1 and 2.
    b = pb.generate_round_robin(make_participants(4), tiebreakers=chain)
    results = {
        (1, 2): (3, 2),
        (2, 3): (9, 0),
        (2, 4): (9, 0),
        (3, 1): (4, 3),
        (1, 4): (2, 1),
        (4, 3): (5, 4),
    }
    for m in list(b.matches):
        for (winner, loser), (scored, allowed) in results.items():
            if {winner, loser} == {m.participant1_id, m.participant2_id}:
                runs = (scored, allowed) if m.participant1_id == winner else (allowed, scored)
                b = pb.report_result(b, m.id, winner, stats={"runs": runs})
    return [(s.participant_id, s.rank) for s in pb.get_standings(b)]


def test_head_to_head_first_beats_run_difference() -> None:
    for relational in (HeadToHeadTiebreaker(), MiniLeagueTiebreaker()):
        assert _table([relational, RUNS])[:2] == [(1, 1), (2, 2)]
        assert _table([RUNS, relational])[:2] == [(2, 1), (1, 2)]


def test_run_difference_settles_what_head_to_head_cannot() -> None:
    # Everyone beat one of the others, so head to head leaves all three level.
    b = pb.generate_round_robin(make_participants(3), tiebreakers=[HeadToHeadTiebreaker(), RUNS])
    beat = {(1, 2): 1, (2, 3): 2, (1, 3): 3}
    for m in pb.get_ready_matches(b):
        winner = beat[
            min(m.participant1_id, m.participant2_id), max(m.participant1_id, m.participant2_id)
        ]
        by = {1: 1, 2: 5, 3: 2}[winner]
        runs = (by, 0) if winner == m.participant1_id else (0, by)
        b = pb.report_result(b, m.id, winner, stats={"runs": runs})
    assert [(s.participant_id, s.rank) for s in pb.get_standings(b)] == [(2, 1), (1, 2), (3, 3)]
