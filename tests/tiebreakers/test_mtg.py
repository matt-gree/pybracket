"""MTR Appendix C tiebreakers: OMW%, GW%, OGW% — averages with floors, not Buchholz sums."""
from __future__ import annotations

import pybracket as pb
import pytest
from pybracket import AdvancementType, BracketSide, Match, MatchStatus
from pybracket.tiebreakers import deserialize_tiebreakers
from pybracket.tiebreakers.base import StandingsContext
from pybracket.tiebreakers.buchholz import BuchholzTiebreaker
from pybracket.tiebreakers.mtg import (
    GameWinPercentage,
    OpponentGameWinPercentage,
    OpponentMatchWinPercentage,
)

from tests.helpers import make_participants


def completed(match_id: int, p1: int, p2: int, winner: int) -> Match:
    return Match(
        id=match_id,
        round_number=1,
        bracket_side=BracketSide.WINNERS,
        participant1_id=p1,
        participant2_id=p2,
        winner_id=winner,
        loser_id=p2 if winner == p1 else p1,
        advancement_type=AdvancementType.RESULT,
        next_winner_match_id=None,
        next_loser_match_id=None,
        status=MatchStatus.COMPLETED,
    )


# The all-play-all pool from the Buchholz tests: wins 1:3, 2:2, 3:1, 4:0, three rounds each.
def _context() -> StandingsContext:
    matches = [
        completed(1, 1, 2, 1),
        completed(2, 1, 3, 1),
        completed(3, 1, 4, 1),
        completed(4, 2, 3, 2),
        completed(5, 2, 4, 2),
        completed(6, 3, 4, 3),
    ]
    return StandingsContext(matches, [1, 2, 3, 4])


def test_omw_averages_floored_opponent_percentages() -> None:
    ctx = _context()
    tb = OpponentMatchWinPercentage()
    # Opponent MW%: player 2 = 2/3, player 3 = 1/3, player 4 = 0 -> floored to 0.33.
    assert tb.score(1, ctx) == pytest.approx((2 / 3 + 1 / 3 + 0.33) / 3)
    # Player 4 faced everyone above: (1.0 + 2/3 + 1/3) / 3.
    assert tb.score(4, ctx) == pytest.approx((1.0 + 2 / 3 + 1 / 3) / 3)


def test_omw_diverges_from_buchholz_when_drops_unbalance_match_counts() -> None:
    """A 2-0 opponent who dropped is a perfect 1.000 for OMW% but only two Buchholz points;
    a grinding 3-2 opponent is three Buchholz points but only 0.600. The two tiebreakers
    order A and B oppositely — this is why MTG events cannot be ranked with Buchholz.
    """
    a, b, x, y = 1, 2, 3, 4
    matches = [
        completed(1, x, a, x),  # A's only opponent X...
        completed(2, x, 5, x),  # ...went 2-0 and dropped
        completed(3, y, b, y),  # B's only opponent Y...
        completed(4, y, 6, y),
        completed(5, y, 7, y),
        completed(6, 8, y, 8),  # ...ground out 3-2
        completed(7, 9, y, 9),
    ]
    ctx = StandingsContext(matches, list(range(1, 10)))
    buchholz = BuchholzTiebreaker()
    omw = OpponentMatchWinPercentage()
    assert buchholz.score(a, ctx) < buchholz.score(b, ctx)  # 2 vs 3
    assert omw.score(a, ctx) > omw.score(b, ctx)  # 1.000 vs 0.600


def test_game_win_percentage_from_per_game_results() -> None:
    b = pb.generate_round_robin(make_participants(3))
    for m in sorted(b.matches, key=lambda m: m.id):
        if m.participant1_id is None or m.participant2_id is None:
            continue
        winner = min(m.participant1_id, m.participant2_id)
        b = pb.report_game(b, m.id, winner)
    ctx = StandingsContext(b.matches, [1, 2, 3])
    gw = GameWinPercentage()
    assert gw.score(1, ctx) == pytest.approx(1.0)  # 2 games, won both
    assert gw.score(2, ctx) == pytest.approx(0.5)  # beat 3, lost to 1
    assert gw.score(3, ctx) == pytest.approx(0.33)  # 0/2, floored
    ogw = OpponentGameWinPercentage()
    assert ogw.score(1, ctx) == pytest.approx((0.5 + 0.33) / 2)


def test_match_level_reporting_degrades_to_the_floor() -> None:
    """No per-game results, no game counts: GW% is the floor for everyone, a no-op that
    tie-breaks nothing rather than crashing or inventing games."""
    ctx = _context()
    gw = GameWinPercentage()
    assert all(gw.score(pid, ctx) == 0.33 for pid in (1, 2, 3, 4))


def test_bye_recipient_omw_is_the_floor_until_they_face_someone() -> None:
    """A bye appends no opponent (the MTR ignores bye rounds in OMW%), so a player whose
    only round was a bye averages over nobody and gets the floor."""
    sw = pb.generate_swiss(
        make_participants(5),
        rounds=3,
        tiebreakers=[pb.WinCountTiebreaker(), OpponentMatchWinPercentage()],
    )
    bye_pid = next(m.winner_id for m in sw.matches if m.status is MatchStatus.BYE)
    for m in pb.get_ready_matches(sw):
        sw = pb.report_result(sw, m.id, m.participant1_id)
    standing = next(s for s in pb.get_standings(sw) if s.participant_id == bye_pid)
    assert standing.wins == 1  # the bye itself scores in their own record
    assert standing.tiebreaker_scores["opp_match_win_pct"] == pytest.approx(0.33)


def test_specs_round_trip_with_custom_floor() -> None:
    chain = [
        pb.WinCountTiebreaker(),
        OpponentMatchWinPercentage(floor=0.25),
        GameWinPercentage(),
        OpponentGameWinPercentage(),
    ]
    sw = pb.generate_swiss(make_participants(8), rounds=3, tiebreakers=chain)
    restored = deserialize_tiebreakers(
        pb.bracket_from_json(pb.bracket_to_json(sw)).config["tiebreakers"]
    )
    assert [tb.name for tb in restored] == [
        "win_count", "opp_match_win_pct", "game_win_pct", "opp_game_win_pct",
    ]
    omw = restored[1]
    assert isinstance(omw, OpponentMatchWinPercentage)
    assert omw.floor == 0.25
