"""Correcting a result without losing what came after it: ``edit_result`` and ``edit_game``."""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

import pybracket as pb
import pytest

from tests.helpers import make_participants

DRAWS = pb.PointsSystem(win=3, draw=1, loss=0)
MAKERS: dict[str, Callable[[], pb.Bracket]] = {
    "single": lambda: pb.generate_single_elim(make_participants(8), third_place_match=True),
    "double": lambda: pb.generate_double_elim(make_participants(7)),
    "gauntlet": lambda: pb.generate_gauntlet(make_participants(8), "dual", opponent_choice=True),
    "robin": lambda: pb.generate_round_robin(make_participants(5), points=DRAWS),
    "league": lambda: pb.generate_league(make_participants(6), divisions=2),
}


def _others(b: pb.Bracket, match_id: int) -> list[pb.Match]:
    return [m for m in b.matches if m.id != match_id]


def _board(b: pb.Bracket) -> dict[str, Any]:
    d = pb.bracket_to_dict(b, include_events=False)
    del d["seq"]
    return d


class TestSameWinner:
    @pytest.mark.parametrize("name", MAKERS)
    def test_everything_after_it_stands(self, name: str) -> None:
        b = pb.play_out(MAKERS[name]())
        for m in b.matches:
            if m.advancement_type is not pb.AdvancementType.RESULT:
                continue
            fixed, signals = pb.edit_result(
                b, m.id, m.winner_id, stats={"runs": (9, 2)}, metadata={"game_id": 88}
            )
            now = pb.get_match(fixed, m.id)
            assert signals == [] and _others(fixed, m.id) == _others(b, m.id)
            assert now.stats == {"runs": {m.participant1_id: 9.0, m.participant2_id: 2.0}}
            assert now.metadata == {**m.metadata, "game_id": 88}
            assert (now.winner_id, now.advancement_type) == (m.winner_id, m.advancement_type)
            pb.check_invariants(fixed)

    def test_only_what_is_given_changes(self) -> None:
        b = pb.report_result(
            MAKERS["single"](), 1, 1, "forfeit", metadata={"game_id": 1}, stats={"runs": (3, 2)}
        )
        m = pb.get_match(pb.edit_result(b, 1, 1, metadata={"note": "x"})[0], 1)
        assert m.metadata == {"game_id": 1, "note": "x"}
        assert m.stats == {"runs": {1: 3.0, 8: 2.0}}
        assert m.advancement_type is pb.AdvancementType.FORFEIT
        m = pb.get_match(pb.edit_result(b, 1, 1, "result")[0], 1)
        assert m.advancement_type is pb.AdvancementType.RESULT

    def test_standings_follow_the_corrected_score(self) -> None:
        b = pb.generate_round_robin(
            make_participants(3), tiebreakers=[pb.AccumulatedTiebreaker("runs", "diff")]
        )
        b = pb.play_out(b, lambda x, y: x if (x.id, y.id) in ((1, 2), (2, 3), (3, 1)) else y)
        first = next(m for m in b.matches if m.winner_id == 2)
        score = {2: 10, first.loser_id: 0}
        b, _ = pb.edit_result(b, first.id, 2, stats={"runs": score})
        assert pb.get_standings(b)[0].participant_id == 2

    def test_a_swiss_result_with_later_rounds_paired(self) -> None:
        b = pb.play_out(pb.generate_swiss(make_participants(8)))
        fixed, signals = pb.edit_result(b, 1, b.matches[0].winner_id, stats={"runs": (9, 2)})
        assert signals == [] and _others(fixed, 1) == _others(b, 1)
        with pytest.raises(pb.BracketStateError, match="edit_swiss_result"):
            pb.edit_result(b, 1, b.matches[0].loser_id)


class TestADifferentOutcome:
    @pytest.mark.parametrize("name", MAKERS)
    def test_same_board_as_unwinding_and_reporting(self, name: str) -> None:
        rng = random.Random(name)
        for _ in range(6):
            b = pb.play_out(MAKERS[name](), lambda x, y: rng.choice((x, y)))
            m = rng.choice([m for m in b.matches if m.advancement_type is not None and m.loser_id])
            two_steps, cleared = pb.unwind_result(b, m.id)
            two_steps = pb.report_result(two_steps, m.id, m.loser_id)
            one, signals = pb.edit_result(b, m.id, m.loser_id)
            assert _board(one) == _board(two_steps)
            assert signals == cleared
            assert one.seq == b.seq + 1
            pb.check_invariants(one)

    def test_the_old_score_does_not_stay_on_the_new_winner(self) -> None:
        b = pb.report_result(MAKERS["single"](), 1, 1, stats={"runs": (3, 2)})
        assert pb.get_match(pb.edit_result(b, 1, 8)[0], 1).stats == {}

    def test_to_and_from_a_draw(self) -> None:
        b = pb.play_out(MAKERS["robin"]())
        m = next(m for m in b.matches if m.loser_id is not None)
        drawn, _ = pb.edit_result(b, m.id, None)
        assert pb.get_match(drawn, m.id).advancement_type is pb.AdvancementType.DRAW
        back, _ = pb.edit_result(drawn, m.id, m.winner_id)
        assert _board(back) == _board(b)
        with pytest.raises(pb.InvalidResultError, match="Draws are not enabled"):
            pb.edit_result(pb.play_out(MAKERS["single"]()), 1, None)

    def test_history_has_one_entry_naming_what_was_cleared(self) -> None:
        b = pb.play_out(MAKERS["single"]())
        b, signals = pb.edit_result(b, 1, 8, audit=pb.Audit(by="matt"))
        event = b.events[-1]
        assert (event.op, event.target, event.audit.by) == ("edit_result", 1, "matt")
        assert event.data["winner_id"] == 8
        assert sorted([1, *event.data["cascaded"]]) == sorted(s.match_id for s in signals)

    def test_refusals(self) -> None:
        b = MAKERS["single"]()
        with pytest.raises(pb.BracketStateError, match="no reported result to edit"):
            pb.edit_result(b, 1, 1)
        with pytest.raises(pb.InvalidResultError, match="1 vs 8"):
            pb.edit_result(pb.report_result(b, 1, 1), 1, 5)
        series = pb.report_game(pb.report_game(pb.set_best_of(b, 3), 1, 1), 1, 1)
        with pytest.raises(pb.InvalidResultError, match="edit_game"):
            pb.edit_result(series, 1, 8)
        assert pb.get_match(pb.edit_result(series, 1, 1, metadata={"a": 1})[0], 1).metadata["a"] == 1


def _series(winners: list[int], best_of: Any = 3, then_play: bool = True) -> pb.Bracket:
    b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), best_of)
    for i, w in enumerate(winners):
        b = pb.report_game(b, 1, w, stats={"runs": (i, i)}, metadata={"game_id": i})
    if then_play:
        while not pb.is_complete(b):
            m = pb.get_ready_matches(b)[0]
            b = pb.report_game(b, m.id, m.participant1_id, metadata={"game_id": f"later{m.id}"})
    return b


class TestEditGame:
    def test_a_score_fix_leaves_the_bracket_alone(self) -> None:
        b = _series([1, 4, 1])
        fixed, signals = pb.edit_game(b, 1, 2, 4, stats={"runs": (1, 7)}, metadata={"game_id": 9})
        game = pb.get_match(fixed, 1).games[1]
        assert (game.stats, game.metadata) == ({"runs": {1: 1.0, 4: 7.0}}, {"game_id": 9})
        assert signals == [] and _others(fixed, 1) == _others(b, 1)

    def test_a_different_game_winner_but_the_same_match_winner(self) -> None:
        b = _series([1, 4, 1, 1], best_of=5)
        fixed, signals = pb.edit_game(b, 1, 4, 1)
        assert signals == [] and _others(fixed, 1) == _others(b, 1)

    def test_the_other_side_won_the_series(self) -> None:
        b = _series([1, 4, 1])
        fixed, signals = pb.edit_game(b, 1, 3, 4)
        assert pb.get_match(fixed, 1).winner_id == 4
        assert [s.match_id for s in signals] == [3]
        assert [g.metadata["game_id"] for g in signals[0].games] == ["later3", "later3"]
        assert {pb.get_match(fixed, 3).participant1_id, pb.get_match(fixed, 3).participant2_id} >= {4}
        pb.check_invariants(fixed)

    def test_the_series_was_not_over_after_all(self) -> None:
        fixed, signals = pb.edit_game(_series([1, 1]), 1, 2, 4)
        m = pb.get_match(fixed, 1)
        assert (m.status, m.series_score) == (pb.MatchStatus.READY, (1, 1))
        assert [s.match_id for s in signals] == [3]
        pb.check_invariants(fixed)

    def test_the_series_was_over_sooner(self) -> None:
        """Game 3 was only played because game 2 was wrong. It goes, and nothing else does."""
        b = _series([1, 4, 1])
        fixed, signals = pb.edit_game(b, 1, 2, 1)
        assert pb.get_match(fixed, 1).series_score == (2, 0)
        assert [(s.match_id, [g.metadata["game_id"] for g in s.games]) for s in signals] == [(1, [2])]
        assert _others(fixed, 1) == _others(b, 1)
        pb.check_invariants(fixed)

    def test_a_correction_mid_series_can_decide_it(self) -> None:
        b = _series([1, 4], then_play=False)
        fixed, signals = pb.edit_game(b, 1, 2, 1)
        assert signals == [] and pb.get_match(fixed, 1).winner_id == 1

    def test_refusals(self) -> None:
        with pytest.raises(pb.BracketStateError, match="no game 4 to edit; it has 3"):
            pb.edit_game(_series([1, 4, 1]), 1, 4, 1)

    @pytest.mark.parametrize("best_of", [3, 5, pb.Series(3, play_all=True)])
    def test_same_match_as_reporting_the_right_games_to_begin_with(self, best_of: Any) -> None:
        rng = random.Random(1)
        for _ in range(60):
            b, winners = _series([], best_of, then_play=False), []
            while pb.get_match(b, 1).status is pb.MatchStatus.READY:
                winners.append(rng.choice((1, 4)))
                b = pb.report_game(b, 1, winners[-1])
            n = rng.randrange(len(winners))
            winners[n] = 5 - winners[n]
            fixed, _ = pb.edit_game(b, 1, n + 1, winners[n])
            right = _series([], best_of, then_play=False)
            for w in winners:
                if pb.get_match(right, 1).status is pb.MatchStatus.READY:
                    right = pb.report_game(right, 1, w)
            assert _board(fixed) == _board(right)


class TestInATournament:
    def _event(self) -> pb.Tournament:
        t = pb.generate_tournament(make_participants(8), [
            pb.PhaseSpec("pools", "round_robin", groups=2,
                         config={"tiebreakers": [pb.AccumulatedTiebreaker("runs", "diff")]}),
            pb.PhaseSpec("cut", "double_elim",
                         entrants=pb.Qualification(pb.top_of_each_group("pools", 2))),
        ])
        t.phases[0].brackets = [pb.play_out(b) for b in t.phases[0].brackets]
        t = pb.advance_phase(t, "cut")
        t.phases[1].brackets = [pb.play_out(b) for b in t.phases[1].brackets]
        return t

    def test_a_score_fix_keeps_the_phase_and_the_ones_after_it(self) -> None:
        t = self._event()
        cut = t.phases[1].brackets[0]
        fixed = pb.edit_phase_result(t, "cut", 1, cut.matches[0].winner_id, stats={"runs": (5, 1)})
        assert _others(fixed.phases[1].brackets[0], 1) == _others(cut, 1)
        m = t.phases[0].brackets[0].matches[0]
        fixed = pb.edit_phase_result(t, "pools", m.id, m.winner_id, metadata={"game_id": 3})
        assert fixed.phases[1] == t.phases[1]

    def test_a_score_that_changes_who_advances_is_still_guarded(self) -> None:
        t = self._event()
        pool = t.phases[0].brackets[0]
        pool = pb.play_out(pb.generate_round_robin(pool.participants, tiebreakers=[
            pb.AccumulatedTiebreaker("runs", "diff")]))
        # Three way tie behind the winner, so runs decide who is second.
        ids = [p.id for p in pool.participants]
        beats = {(ids[1], ids[2]), (ids[2], ids[3]), (ids[3], ids[1])}
        t.phases[0].brackets[0] = pb.play_out(
            pb.generate_round_robin(pool.participants,
                                    tiebreakers=[pb.AccumulatedTiebreaker("runs", "diff")]),
            lambda a, b: a if ids[0] == a.id or (a.id, b.id) in beats else b,
        )
        t = pb.advance_phase(pb.revert_phase(t, "cut"), "cut", ties="seed")
        m = next(m for m in t.phases[0].brackets[0].matches
                 if (m.winner_id, m.loser_id) == (ids[3], ids[1]))
        blowout = {"runs": {ids[3]: 50, ids[1]: 0}}
        assert pb.edit_changes_advancement(t, "pools", m.id, ids[3], stats=blowout) == ["cut"]
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.edit_phase_result(t, "pools", m.id, ids[3], stats=blowout)

    def test_one_game_of_a_series(self) -> None:
        t = self._event()
        b = pb.set_best_of(pb.generate_double_elim(t.phases[1].brackets[0].participants), 3)
        t.phases[1].brackets[0] = b
        m = b.matches[0]
        for w in (m.participant1_id, m.participant2_id, m.participant1_id):
            t.phases[1].brackets[0] = pb.report_game(t.phases[1].brackets[0], m.id, w)
        fixed = pb.edit_phase_result(t, "cut", m.id, m.participant2_id, game=3)
        assert pb.get_match(fixed.phases[1].brackets[0], m.id).winner_id == m.participant2_id
        assert fixed.events[-1].data["game_number"] == 3
        assert fixed.phases[1].brackets[0].events[-1].op == "edit_game"


def test_a_half_played_grand_final_reset_comes_back_in_the_signals() -> None:
    b = pb.set_best_of(
        pb.generate_double_elim(make_participants(4)), 1,
        side_overrides={("grand_final", 2): 3},
    )
    while (ready := pb.get_ready_matches(b))[0].bracket_side is not pb.BracketSide.GRAND_FINAL:
        b = pb.report_result(b, ready[0].id, ready[0].participant1_id)
    first = ready[0]
    winners_side = next(m.winner_id for m in b.matches if m.next_winner_match_id == first.id
                        and m.bracket_side is pb.BracketSide.WINNERS)
    other = first.participant2_id if first.participant1_id == winners_side else first.participant1_id
    b = pb.report_result(b, first.id, other)
    reset = pb.get_ready_matches(b)[0]
    b = pb.report_game(b, reset.id, other, metadata={"game_id": 7})
    _, signals = pb.edit_result(b, first.id, winners_side)
    lost = {s.match_id: [g.metadata["game_id"] for g in s.games] for s in signals}
    assert lost[reset.id] == [7]
