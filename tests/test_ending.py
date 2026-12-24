"""Play that stops short: ending a series, a bracket, a phase or an event, and undoing it."""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

import pybracket as pb
import pytest

from tests.helpers import make_participants

TEAMS = ("Team A", "Team B")
PAIRINGS = tuple((a, b) for a in ("Mario", "Luigi", "Peach") for b in ("Bowser", "Wario", "Birdo"))
DRAWS = pb.PointsSystem(win=3, draw=1, loss=0)


def _board(b: pb.Bracket) -> dict[str, Any]:
    return {k: v for k, v in pb.bracket_to_dict(b, include_events=False).items() if k != "seq"}


def _night(best_of: int = 9, games: tuple[Any, ...] = PAIRINGS) -> pb.Bracket:
    """A Triple Play night: two teams of three, everyone meeting everyone on the other side."""
    series = pb.Series(best_of, play_all=True, games=games)
    return pb.set_best_of(pb.generate_single_elim(pb.players(TEAMS)), series)


def _play(b: pb.Bracket, match_id: int, winners: str | list[Any]) -> pb.Bracket:
    m = pb.get_match(b, match_id)
    sides = {"1": m.participant1_id, "2": m.participant2_id}
    for w in winners:
        b = pb.report_game(b, match_id, sides[str(w)], metadata={"n": len(b.events)})
    return b


class TestEndSeries:
    def test_a_night_cut_short_goes_to_the_leader_and_keeps_its_games(self) -> None:
        b = _play(_night(), 1, "1121121")
        done = pb.end_series(b, 1, metadata={"why": "late"}, audit=pb.Audit(by="matt"))
        m = pb.get_match(done, 1)
        assert (m.winner_id, m.series_score, len(m.games)) == (1, (5, 2), 7)
        assert m.metadata["why"] == "late"
        assert pb.get_winner(done).name == "Team A"
        event = done.events[-1]
        assert (event.op, event.data["score"], event.audit.by) == ("end_series", [5, 2], "matt")
        pb.check_invariants(done)

    def test_someone_else_can_be_given_it(self) -> None:
        b = pb.end_series(_play(_night(), 1, "112"), 1, 2, advancement_type="forfeit")
        m = pb.get_match(b, 1)
        assert (m.winner_id, m.advancement_type) == (2, pb.AdvancementType.FORFEIT)

    def test_level(self) -> None:
        with pytest.raises(pb.InvalidResultError, match="level at 1-1"):
            pb.end_series(_play(_night(), 1, "12"), 1)
        league = pb.set_best_of(pb.generate_league(pb.players(TEAMS), points=DRAWS), 5)
        b = pb.end_series(_play(league, 1, "12"), 1)
        assert pb.get_match(b, 1).advancement_type is pb.AdvancementType.DRAW

    def test_refusals(self) -> None:
        with pytest.raises(pb.BracketStateError, match="report_result"):
            pb.end_series(_night(), 1)
        with pytest.raises(pb.BracketStateError, match="already settled"):
            pb.end_series(_play(_night(1, ()), 1, "1"), 1)
        with pytest.raises(pb.InvalidResultError, match="end_series"):
            pb.report_result(_play(_night(), 1, "1"), 1, 1)

    def test_resuming_puts_it_back(self) -> None:
        b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), 5)
        b = _play(b, 1, "11")
        ended = pb.end_series(b, 1)
        resumed, signals = pb.resume_series(ended, 1)
        assert signals == [] and _board(resumed) == _board(b)

        later = pb.play_out(ended)
        resumed, signals = pb.resume_series(later, 1)
        assert [s.match_id for s in signals] == [3]
        assert pb.get_match(resumed, 1).status is pb.MatchStatus.READY
        pb.check_invariants(resumed)
        with pytest.raises(pb.BracketStateError, match="not ended early"):
            pb.resume_series(resumed, 1)
        with pytest.raises(pb.BracketStateError, match="not ended early"):
            pb.resume_series(_play(_night(1, ()), 1, "1"), 1)

    def test_correcting_a_game_does_not_reopen_it(self) -> None:
        b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), 7)
        led = pb.play_out(pb.end_series(_play(b, 1, "112"), 1))
        fixed, signals = pb.edit_game(led, 1, 3, 4, stats={"runs": (1, 2)})
        assert signals == [] and pb.get_match(fixed, 3) == pb.get_match(led, 3)

        fixed, signals = pb.edit_game(led, 1, 1, 4)  # 1-2: the other side was leading
        assert pb.get_match(fixed, 1).winner_id == 4
        assert [s.match_id for s in signals] == [3]
        pb.check_invariants(fixed)

        ruled = pb.play_out(pb.end_series(_play(b, 1, "112"), 1, 4))
        fixed, signals = pb.edit_game(ruled, 1, 3, 1)  # given to 4 whatever the score
        assert signals == [] and pb.get_match(fixed, 1).winner_id == 4

        level, _ = pb.edit_game(pb.end_series(_play(b, 1, "1121"), 1), 1, 1, 4)
        assert pb.get_match(level, 1).status is pb.MatchStatus.READY  # 2-2 decides nothing

    def test_swiss_with_later_rounds_paired(self) -> None:
        b = pb.set_best_of(pb.generate_swiss(make_participants(4), rounds=2), 5)
        b = pb.end_series(_play(b, 1, "1"), 1)
        b = pb.advance_swiss_round(pb.report_result(b, 2, b.matches[1].participant1_id))
        with pytest.raises(pb.BracketStateError, match="SwissEditPolicy"):
            pb.resume_series(b, 1)


class TestALevelNight:
    """Two teams of two is four games, and three against two is six, so either can end level."""

    def test_one_deciding_game(self) -> None:
        b = _play(_night(4, ("a", "b", "c", "d")), 1, "1212")
        m = pb.get_match(b, 1)
        assert (m.status, m.modes_left) == (pb.MatchStatus.READY, [])
        pb.check_invariants(b)
        done = pb.report_game(b, 1, 2, mode="c")
        m = pb.get_match(done, 1)
        assert (m.winner_id, m.series_score, m.game_plan[4]) == (2, (2, 3), "c")
        pb.check_invariants(done)
        assert pb.bracket_from_json(pb.bracket_to_json(done)) == done
        assert _board(pb.unwind_game(done, 1)[0]) == _board(b)
        assert pb.get_match(pb.unwind_result(done, 1)[0], 1).modes_left == ["a", "b", "c", "d"]

    def test_no_deciding_game_when_it_is_not_level(self) -> None:
        assert pb.get_winner(_play(_night(4, ()), 1, "1112")).id == 1

    def test_a_correction_can_make_the_decider_unnecessary(self) -> None:
        b = _play(_night(4, ("a", "b", "c", "d")), 1, "12122")
        fixed, signals = pb.edit_game(b, 1, 2, 1)
        assert pb.get_match(fixed, 1).series_score == (3, 1)
        assert [len(s.games) for s in signals] == [1]
        pb.check_invariants(fixed)

    def test_an_even_best_of_is_still_refused(self) -> None:
        with pytest.raises(pb.ValidationError, match="even best_of"):
            pb.set_best_of(pb.generate_single_elim(make_participants(4)), 4)


def test_pairings_can_be_pairs() -> None:
    b = pb.report_game(_night(), 1, 1, mode=("Mario", "Wario"))
    again = pb.bracket_from_json(pb.bracket_to_json(b))
    assert again == b
    for board in (b, again):
        assert ("Mario", "Wario") not in pb.get_match(board, 1).modes_left
        board = pb.report_game(board, 1, 2, mode=["Peach", "Birdo"])
        assert pb.get_match(board, 1).game_plan[:2] == [("Mario", "Wario"), ("Peach", "Birdo")]


class TestEndBracket:
    def _semis(self) -> pb.Bracket:
        """1 is in the final; 2 and 3 have a semifinal to play."""
        b = pb.generate_single_elim(make_participants(8), third_place_match=True)
        for mid in (1, 2, 3, 4, 5):
            b = pb.report_result(b, mid, pb.get_match(b, mid).participant1_id)
        return b

    def test_nobody_won(self) -> None:
        b = pb.end_bracket(self._semis())
        assert b.state is pb.BracketState.COMPLETE and pb.is_complete(b)
        assert pb.get_winner(b) is None and pb.get_ready_matches(b) == []
        placed = [(p.participant_id, p.position_label) for p in pb.get_placements(b)]
        assert placed[:3] == [(1, "Top 3"), (2, "Top 3"), (3, "Top 3")]
        assert placed[3:] == [(4, "4th"), *((p, "Top 8") for p in (5, 6, 7, 8))]
        assert "No winner" in str(b) and "ended early" in str(b)
        assert {r.status for r in pb.match_rows(b)} == {"completed", "not_needed"}

    def test_naming_the_winner(self) -> None:
        b = pb.end_bracket(self._semis(), 3)
        assert pb.get_winner(b).id == 3
        placed = [(p.participant_id, p.position_label) for p in pb.get_placements(b)]
        assert placed[:3] == [(3, "1st"), (1, "Top 3"), (2, "Top 3")]
        with pytest.raises(pb.InvalidResultError, match="not still in"):
            pb.end_bracket(self._semis(), 4)

    def test_only_the_third_place_match_is_left(self) -> None:
        b = self._semis()
        b = pb.report_result(b, 6, 2)
        final = next(m for m in pb.get_ready_matches(b) if not m.metadata.get("consolation"))
        b = pb.report_result(b, final.id, 2)
        with pytest.raises(pb.InvalidResultError, match="already played"):
            pb.end_bracket(b, 1)
        done = pb.end_bracket(b)
        assert pb.get_winner(done).id == 2
        assert [p.position_label for p in pb.get_placements(done)][:4] == [
            "1st", "2nd", "Top 4", "Top 4",
        ]

    def test_grand_final_reset_still_to_play(self) -> None:
        b = pb.generate_double_elim(make_participants(4))
        while (m := pb.get_ready_matches(b)[0]).bracket_side is not pb.BracketSide.GRAND_FINAL:
            b = pb.report_result(b, m.id, m.participant1_id)
        lower = next(x.winner_id for x in b.matches if x.next_winner_match_id == m.id
                     and x.bracket_side is pb.BracketSide.LOSERS)
        b = pb.end_bracket(pb.report_result(b, m.id, lower))
        assert pb.get_winner(b) is None
        assert [p.position_label for p in pb.get_placements(b)][:3] == ["Top 2", "Top 2", "3rd"]

    def test_a_deciding_set_somebody_leaves_is_not_an_ending(self) -> None:
        b = pb.generate_double_elim(make_participants(4))
        while len(ready := pb.get_ready_matches(b)) and ready[0].bracket_side.value != "grand_final":
            b = pb.report_result(b, ready[0].id, ready[0].participant1_id)
        final = pb.get_ready_matches(b)[0]
        b = pb.report_result(b, final.id, final.participant2_id)
        b, _ = pb.withdraw(b, final.participant2_id, "forfeit_remaining")
        winner = pb.get_winner(b)
        assert winner is not None and winner.id == final.participant1_id
        assert [p.position for p in pb.get_placements(b)] == [1, 2, 3, 4]

    @pytest.mark.parametrize("make", [
        lambda: pb.generate_round_robin(make_participants(6)),
        lambda: pb.generate_league(make_participants(6), divisions=2),
        lambda: pb.generate_swiss(make_participants(6), rounds=4),
    ])
    def test_a_table_is_ranked_as_it_stands(self, make: Callable[[], pb.Bracket]) -> None:
        b = make()
        for m in pb.get_ready_matches(b)[:3]:
            b = pb.report_result(b, m.id, m.participant1_id)
        done = pb.end_bracket(b)
        assert pb.get_standings(done) == pb.get_standings(b)
        assert pb.get_winner(done).id == pb.get_standings(b)[0].participant_id
        with pytest.raises(pb.InvalidResultError, match="won on its table"):
            pb.end_bracket(b, 1)
        assert pb.get_winner(pb.end_bracket(make())) is None  # nothing was played

    def test_neither_finalist_turned_up(self) -> None:
        b = pb.generate_single_elim(make_participants(4))
        b = pb.report_result(pb.report_result(b, 1, 1), 2, 2)
        b = pb.report_double_forfeit(b, 3)
        assert [(p.position, p.position_label) for p in pb.get_placements(b)] == [
            (1, "Top 2"), (2, "Top 2"), (3, "Top 4"), (4, "Top 4"),
        ]
        assert str(b).endswith("No winner.")

    def test_refusals(self) -> None:
        done = pb.play_out(self._semis())
        with pytest.raises(pb.BracketStateError, match="already complete"):
            pb.end_bracket(done)
        with pytest.raises(pb.BracketStateError, match="not ended early"):
            pb.resume_bracket(done)
        with pytest.raises(pb.BracketStateError, match="already ended"):
            pb.end_bracket(pb.end_bracket(self._semis()))
        with pytest.raises(pb.BracketStateError, match="DRAFT"):
            pb.end_bracket(pb.generate_single_elim(make_participants(4), state="draft"))
        with pytest.raises(pb.InvalidResultError, match="several players"):
            pb.end_bracket(pb.generate_single_elim(make_participants(8), survivors=2), 1)

    def test_a_score_can_still_be_fixed(self) -> None:
        b = pb.end_bracket(self._semis())
        fixed, signals = pb.edit_result(b, 1, 1, stats={"runs": (4, 1)})
        assert signals == [] and fixed.config == b.config
        pb.check_invariants(fixed)

    def test_nothing_else_changes_an_ended_bracket(self) -> None:
        elim = pb.end_bracket(self._semis())
        series = pb.set_best_of(pb.generate_swiss(make_participants(4)), 5)
        series = pb.end_series(_play(series, 1, "11"), 1)
        swiss = pb.end_bracket(_play(series, 2, "1"))
        league = pb.end_bracket(pb.generate_league(make_participants(6)))
        keep, new = pb.SwissEditPolicy.KEEP, pb.Participant(99, 99, "New")
        pid = swiss.matches[0].participant1_id
        refused: list[Callable[[], Any]] = [
            lambda: pb.report_result(elim, 6, 2),
            lambda: pb.report_results(elim, [pb.MatchResult(6, 2)]),
            lambda: pb.report_game(elim, 6, 2),
            lambda: pb.report_draw(league, 1),
            lambda: pb.report_double_forfeit(elim, 6),
            lambda: pb.report_double_forfeit(league, 1),
            lambda: pb.edit_result(elim, 1, None, "double_forfeit"),
            lambda: pb.add_participant(elim, new),
            lambda: pb.report_choice(elim, 6, 2),
            lambda: pb.edit_result(elim, 1, 8),
            lambda: pb.edit_game(swiss, 1, 1, swiss.matches[0].participant2_id),
            lambda: pb.edit_game(swiss, 2, 1, swiss.matches[1].participant1_id),
            lambda: pb.unwind_result(elim, 1),
            lambda: pb.unwind_game(swiss, 1),
            lambda: pb.end_series(swiss, 2),
            lambda: pb.resume_series(swiss, 1),
            lambda: pb.advance_swiss_round(swiss),
            lambda: pb.edit_swiss_result(swiss, 1, pid, keep),
            lambda: pb.unwind_swiss_result(swiss, 1, keep),
            lambda: pb.unwind_swiss_game(swiss, 1, keep),
            lambda: pb.withdraw(league, 1, "expunge"),
            lambda: pb.substitute(league, 1, new),
            lambda: pb.add_participant(league, new),
            lambda: pb.with_participants(league, make_participants(4)),
            lambda: pb.reseed(league, [6, 5, 4, 3, 2, 1]),
            lambda: pb.set_best_of(league, 3),
            lambda: pb.with_home_away(league),
        ]
        for i, op in enumerate(refused):
            with pytest.raises(pb.BracketStateError, match="ended early"):
                op()
                pytest.fail(f"operation {i} was allowed")

    def test_withdrawing_after_the_end(self) -> None:
        """A player leaving later in the event is marked out of the pools that were cut short."""
        b = pb.generate_round_robin(make_participants(4))
        left, signals = pb.withdraw(pb.end_bracket(b), 1, "forfeit_remaining")
        assert signals == []
        pb.check_invariants(left)
        with pytest.raises(pb.BracketStateError, match="withdrew after"):
            pb.resume_bracket(left)
        back = pb.resume_bracket(pb.reinstate(left, 1)[0])
        assert _board(back) == _board(b)

    def test_a_forfeit_from_before_the_end_cannot_be_taken_back(self) -> None:
        b = pb.withdraw(pb.generate_round_robin(make_participants(4)), 1, "forfeit_remaining")[0]
        done = pb.end_bracket(b)
        with pytest.raises(pb.BracketStateError, match="ended early"):
            pb.reinstate(done, 1)
        pb.reinstate(pb.resume_bracket(done), 1)


def _event() -> pb.Tournament:
    return pb.generate_tournament(make_participants(8), [
        pb.PhaseSpec("pools", "round_robin", groups=2),
        pb.PhaseSpec("cut", "single_elim",
                     entrants=pb.Qualification(pb.top_of_each_group("pools", 2))),
    ])


def _play_some(t: pb.Tournament, phase: int, n: int) -> pb.Tournament:
    for i, b in enumerate(t.phases[phase].brackets):
        for m in pb.get_ready_matches(b)[:n]:
            b = pb.report_result(b, m.id, m.participant1_id)
        t.phases[phase].brackets[i] = b
    return t


def _same(a: pb.Tournament, b: pb.Tournament) -> bool:
    return [[_board(x) for x in p.brackets] for p in a.phases] == [
        [_board(x) for x in p.brackets] for p in b.phases
    ]


class TestTournaments:
    def test_pools_running_late(self) -> None:
        t = _play_some(_event(), 0, 4)
        assert not pb.is_phase_draftable(t, "cut")
        cut = pb.advance_phase(pb.end_phase(t, "pools", audit=pb.Audit(by="matt")), "cut")
        expect = {s.participant_id for b in t.phases[0].brackets for s in pb.get_standings(b)[:2]}
        assert {p.id for p in cut.phases[1].brackets[0].participants} == expect
        assert [e.op for e in cut.events][1:] == ["end_phase", "draft_phase", "publish_phase"]
        assert cut.phases[0].brackets[1].events[-1].op == "end_bracket"

        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.resume_phase(cut, "pools")
        back = pb.resume_phase(pb.revert_phase(cut, "cut"), "pools")
        assert _same(back, t)

    def test_one_group(self) -> None:
        t = pb.end_phase(_play_some(_event(), 0, 2), "pools", group=1)
        assert [pb.is_complete(b) for b in t.phases[0].brackets] == [False, True]
        assert not pb.phase_is_complete(t, "pools")
        assert pb.phase_is_complete(pb.end_phase(t, "pools"), "pools")

    def test_the_final_goes_unplayed(self) -> None:
        t = pb.advance_phase(pb.end_phase(_play_some(_event(), 0, 4), "pools"), "cut")
        t = _play_some(t, 1, 2)
        shared = pb.tournament_placements(pb.end_phase(t, "cut"))
        assert [p.position_label for p in shared][:2] == ["Top 2", "Top 2"]
        champion = t.phases[1].brackets[0].matches[-1].participant2_id
        named = pb.tournament_placements(pb.end_phase(t, "cut", champion))
        assert (named[0].participant_id, named[0].position_label) == (champion, "1st")
        assert len(named) == 8

    def test_playoffs_never_happened(self) -> None:
        t = _play_some(_event(), 0, 4)
        with pytest.raises(pb.BracketStateError, match="not complete"):
            pb.tournament_placements(t)
        done = pb.end_tournament(t)
        assert done.events[-1].data["skipped"] == ["cut"]
        placed = pb.tournament_placements(done)
        assert len(placed) == 8 and placed[0].position_label == "Top 2"  # each pool's leader
        again = pb.tournament_from_json(pb.tournament_to_json(done))
        assert pb.tournament_placements(again) == placed
        for op in (pb.draft_phase, pb.preview_phase, pb.publish_phase, pb.revert_phase,
                   pb.end_phase, pb.resume_phase):
            with pytest.raises(pb.BracketStateError, match="tournament was ended early"):
                op(done, "cut")
        assert _same(pb.resume_tournament(done), t)

    def test_resuming_leaves_a_phase_ended_on_its_own(self) -> None:
        t = pb.advance_phase(pb.end_phase(_play_some(_event(), 0, 3), "pools"), "cut")
        back = pb.resume_tournament(pb.end_tournament(t))
        assert _same(back, t) and pb.phase_is_complete(back, "pools")

    def test_a_drafted_phase_is_skipped(self) -> None:
        t = pb.draft_phase(pb.end_phase(_play_some(_event(), 0, 4), "pools"), "cut")
        with pytest.raises(pb.BracketStateError, match="hasn't started"):
            pb.end_phase(t, "cut")
        assert len(pb.tournament_placements(pb.end_tournament(t))) == 8

    def test_refusals(self) -> None:
        t = _event()
        with pytest.raises(pb.BracketStateError, match="hasn't started"):
            pb.end_phase(t, "cut")
        with pytest.raises(pb.ValidationError, match="group="):
            pb.end_phase(t, "pools", 1)
        with pytest.raises(pb.ValidationError, match="no group 5"):
            pb.end_phase(t, "pools", group=5)
        with pytest.raises(pb.BracketStateError, match="not ended early"):
            pb.resume_phase(t, "pools")
        with pytest.raises(pb.BracketStateError, match="not ended early"):
            pb.resume_tournament(t)
        t.phases[0].brackets = [pb.play_out(b) for b in t.phases[0].brackets]
        with pytest.raises(pb.BracketStateError, match="already complete"):
            pb.end_phase(t, "pools")
        t = pb.advance_phase(t, "cut")
        t.phases[1].brackets = [pb.play_out(b) for b in t.phases[1].brackets]
        with pytest.raises(pb.BracketStateError, match="already complete"):
            pb.end_tournament(t)


def test_a_team_triple_play_tournament_with_a_night_cut_short() -> None:
    rng = random.Random(3)
    b = pb.set_best_of(
        pb.generate_single_elim(pb.players(["A", "B", "C", "D"])),
        pb.Series(9, play_all=True, games=PAIRINGS),
    )
    b = pb.end_series(_play(b, 1, "11212"), 1)
    while not pb.is_complete(b):
        m = pb.get_ready_matches(b)[0]
        b = pb.report_game(b, m.id, rng.choice([m.participant1_id, m.participant2_id]),
                           mode=rng.choice(m.modes_left))
        pb.check_invariants(b)
    assert pb.get_winner(b) is not None
