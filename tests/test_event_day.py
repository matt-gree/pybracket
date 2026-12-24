"""What goes wrong on the day: ties at the cut, pools finishing at different times, latecomers,
and matches nobody turns up for."""

from __future__ import annotations

import random
from typing import Any

import pybracket as pb
import pytest
from pybracket import PhaseSpec, Qualification
from pybracket import tournament as tn

from tests.helpers import make_participants

VOID = pb.WithdrawalPolicy.VOID_REMAINING
FORFEIT = pb.WithdrawalPolicy.FORFEIT_REMAINING


def _event(
    n: int = 8, groups: int = 2, take: list | None = None, fmt: str = "single_elim", **config: Any
) -> pb.Tournament:
    return pb.generate_tournament(
        make_participants(n),
        [
            PhaseSpec("pools", "round_robin", groups=groups),
            PhaseSpec("cut", fmt, config=config, entrants=Qualification(
                take or pb.top_of_each_group("pools", 2))),
        ],
    )


def _play(t: pb.Tournament, *groups: int, phase: int = 0, pick: Any = None) -> pb.Tournament:
    for g in groups or range(len(t.phases[phase].brackets)):
        b = t.phases[phase].brackets[g]
        t.phases[phase].brackets[g] = pb.play_out(b, pick) if pick else pb.play_out(b)
    return t


def _ring(*level: int) -> Any:
    """The better seed wins, except that three players beat each other in a circle."""
    a, b, c = level

    def pick(x: pb.Participant, y: pb.Participant) -> pb.Participant:
        by_id = {x.id: x, y.id: y}
        for winner, loser in ((a, b), (b, c), (c, a)):
            if set(by_id) == {winner, loser}:
                return by_id[winner]
        return min(x, y, key=lambda p: p.seed)

    return pick


def _cut(t: pb.Tournament) -> pb.Bracket:
    b = t.phases[1].brackets[0]
    pb.check_invariants(b)
    return b


def _seeds(b: pb.Bracket) -> list[Any]:
    return [p.id for p in sorted(b.participants, key=lambda p: p.seed)]


def _same(t: pb.Tournament) -> pb.Tournament:
    """Through JSON and back, which must change nothing."""
    back = pb.tournament_from_json(pb.tournament_to_json(t))
    assert pb.tournament_to_dict(back) == pb.tournament_to_dict(t)
    return back


class TestRedrafting:
    def test_a_published_phase_is_never_replaced(self) -> None:
        t = pb.advance_phase(_play(_event()), "cut")
        cut = t.phases[1].brackets[0]
        t.phases[1].brackets[0] = pb.report_result(cut, pb.get_ready_matches(cut)[0].id, 1)
        for redo in (pb.draft_phase, pb.advance_phase, pb.preview_phase):
            with pytest.raises(pb.BracketStateError, match="revert_phase"):
                redo(t, "cut")
        assert pb.draft_phase(pb.revert_phase(t, "cut"), "cut").phases[1].brackets

    def test_a_draft_can_be_drafted_again(self) -> None:
        t = pb.draft_phase(_play(_event()), "cut")
        assert _seeds(_cut(pb.draft_phase(t, "cut", [4, 3, 2, 1]))) == [4, 3, 2, 1]


class TestAcrossPools:
    def test_best_overall_compares_the_pools(self) -> None:
        t = _play(_event(take=pb.top("pools", 4)))
        # 1 and 4 shared a pool, so the two runners-up trade places.
        assert _seeds(_cut(pb.advance_phase(t, "cut"))) == [1, 2, 4, 3]
        assert [r.participant_id for r in pb.phase_results(t, "pools")][:4] == [1, 2, 3, 4]

    def test_best_thirds(self) -> None:
        take = pb.top_of_each_group("pools", 2) + pb.best_of_place("pools", 3, 2)
        t = _play(_event(12, 3, take=take), pick=lambda a, b: a if a.seed < b.seed else b)
        with pytest.raises(pb.CutoffTieError) as e:
            pb.draft_phase(t, "cut")  # three thirds with one win each, and two places
        [tie] = e.value.ties
        assert (tie.group, tie.place, tie.seats, len(tie.participant_ids)) == (None, 3, 2, 3)
        ruled = pb.break_tie(t, "pools", list(tie.participant_ids)[::-1])
        ids = set(_seeds(_cut(pb.draft_phase(ruled, "cut"))))
        assert set(tie.participant_ids[1:]) <= ids and tie.participant_ids[0] not in ids
        _same(ruled)

    def test_uneven_pools_compare_on_averages(self) -> None:
        # Pools of 4 and 3. In the small pool 2nd place is 1-1, in the large one 2-1.
        t = _play(_event(7, 2, take=pb.top_of_each_group("pools", 1)
                         + pb.best_of_place("pools", 2, 1)))
        big = t.phases[0].brackets[1]
        assert len(big.participants) == 4
        second = pb.get_standings(big)[1].participant_id
        assert _seeds(_cut(pb.draft_phase(t, "cut")))[-1] == second

    def test_asking_for_more_thirds_than_there_are(self) -> None:
        t = _play(_event(take=pb.best_of_place("pools", 3, 3)))
        with pytest.raises(pb.ValidationError, match="2 of 'pools'"):
            pb.draft_phase(t, "cut")

    def test_a_single_table_is_unchanged(self) -> None:
        t = pb.generate_tournament(make_participants(8), [
            PhaseSpec("season", "league", groups=2),
            PhaseSpec("cut", "single_elim", entrants=Qualification(pb.top("season", 2))),
        ])
        _play(t)
        table = pb.get_standings(t.phases[0].brackets[0])
        order = [r.participant_id for r in pb.phase_results(t, "season")]
        assert order == [s.participant_id for s in table]


class TestTiesAtTheCut:
    def _tied(self) -> pb.Tournament:
        t = _play(_event(), pick=_ring(4, 5, 8))
        return t

    def test_refused_and_named(self) -> None:
        t = self._tied()
        [tie] = pb.cutoff_ties(t, "cut")
        assert (tie.phase, tie.group, tie.place, tie.seats) == ("pools", 0, 2, 1)
        assert set(tie.participant_ids) == {4, 5, 8}
        with pytest.raises(pb.CutoffTieError, match="play_tiebreak") as e:
            pb.draft_phase(t, "cut")
        assert e.value.ties == [tie]
        assert e.value.details["ties"][0]["participant_ids"] == list(tie.participant_ids)

    def test_a_tie_that_decides_nothing_is_fine(self) -> None:
        t = _play(_event(take=pb.top_of_each_group("pools", 4)), pick=_ring(4, 5, 8))
        assert pb.cutoff_ties(t, "cut") == []
        assert len(_cut(pb.draft_phase(t, "cut")).participants) == 8

    def test_by_seed_is_recorded(self) -> None:
        t = pb.draft_phase(self._tied(), "cut", ties="seed")
        assert set(_seeds(_cut(t))) == {1, 2, 3, 4}
        assert t.events[-1].data["ties_by_seed"] == [[4, 5, 8]]

    def test_naming_everyone_settles_it(self) -> None:
        assert _seeds(_cut(pb.draft_phase(self._tied(), "cut", [1, 2, 8, 3]))) == [1, 2, 8, 3]

    def test_a_ruling(self) -> None:
        t = pb.break_tie(self._tied(), "pools", [8, 5, 4])
        assert pb.cutoff_ties(t, "cut") == []
        t = pb.advance_phase(_same(t), "cut")
        assert set(_seeds(_cut(t))) == {1, 2, 3, 8}
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.break_tie(t, "pools", [5, 4, 8])
        again = pb.break_tie(pb.revert_phase(t, "cut"), "pools", [5, 4, 8])
        assert set(_seeds(_cut(pb.draft_phase(again, "cut")))) == {1, 2, 3, 5}
        for wrong in ([4, 5], [4, 5, 8, 1], [4, 4, 5], []):
            with pytest.raises(pb.ValidationError, match="level"):
                pb.break_tie(self._tied(), "pools", wrong)

    def test_a_ruling_lapses_with_the_tie(self) -> None:
        t = pb.break_tie(self._tied(), "pools", [8, 5, 4])
        m = next(m for m in t.phases[0].brackets[0].matches
                 if {m.participant1_id, m.participant2_id} == {4, 8})
        t = pb.edit_phase_result(t, "pools", m.id, 4)
        assert set(_seeds(_cut(pb.draft_phase(t, "cut")))) == {1, 2, 3, 4}

    def test_run_difference(self) -> None:
        t = self._tied()
        pool = t.phases[0].brackets[0]
        for m in pool.matches:
            pool, _ = pb.edit_result(
                pool, m.id, m.winner_id,
                stats={"runs": {m.winner_id: 9 if m.winner_id == 5 else 3, m.loser_id: 1}},
            )
        t.phases[0].brackets[0] = pool
        chain = [pb.WinCountTiebreaker(), pb.HeadToHeadTiebreaker(), pb.AccumulatedTiebreaker("runs")]
        t = pb.set_phase_tiebreakers(t, "pools", chain)
        assert t.phases[0].config["tiebreakers"] == t.phases[0].brackets[1].config["tiebreakers"]
        assert 5 in _seeds(_cut(pb.draft_phase(_same(t), "cut")))
        back = pb.set_phase_tiebreakers(t, "pools", None)
        assert "tiebreakers" not in back.phases[0].config
        assert pb.cutoff_ties(back, "cut")
        with pytest.raises(pb.BracketStateError):
            pb.set_tiebreakers(pb.generate_single_elim(make_participants(4)), None)


class TestPlayingItOff:
    def _pool(self, **options: Any) -> pb.Bracket:
        return pb.play_out(pb.generate_round_robin(make_participants(4), **options), _ring(2, 3, 4))

    def _win(self, b: pb.Bracket, *order: int) -> pb.Bracket:
        while ready := pb.get_ready_matches(b):
            m = ready[0]
            better = min((m.participant1_id, m.participant2_id), key=order.index)
            b = pb.report_result(b, m.id, better)
        return b

    def test_it_only_orders_the_tie(self) -> None:
        pool = self._pool()
        b = pb.play_tiebreak(pool, [2, 3, 4])
        assert [r.name for r in b.rounds[-3:]] == [f"Tiebreak Round {i}" for i in (1, 2, 3)]
        assert b.state is pb.BracketState.PUBLISHED and not pb.is_complete(b)
        b = self._win(b, 4, 2, 3)
        pb.check_invariants(b)
        table = pb.get_standings(b)
        assert [(s.participant_id, s.rank) for s in table] == [(1, 1), (4, 2), (2, 3), (3, 4)]
        assert {s.participant_id: s.wins for s in table} == {
            s.participant_id: s.wins for s in pb.get_standings(pool)
        }
        assert pb.bracket_from_json(pb.bracket_to_json(b)) == b

    def test_still_level_goes_again(self) -> None:
        b = pb.play_tiebreak(self._pool(), [2, 3, 4])
        b = pb.play_out(b, _ring(2, 3, 4))
        assert [s.rank for s in pb.get_standings(b)] == [1, 2, 2, 2]
        b = self._win(pb.play_tiebreak(b, [2, 3, 4], best_of=3), 3, 4, 2)
        assert [s.participant_id for s in pb.get_standings(b)] == [1, 3, 4, 2]

    def test_a_later_set_moves_only_who_played_it(self) -> None:
        """Four level; two pairs come out of the first set; a playoff between the lower pair must
        not lift its winner past the upper pair."""
        b = pb.generate_round_robin(make_participants(4), points=pb.PointsSystem())
        for m in b.matches:
            b = pb.report_draw(b, m.id)
        b = pb.play_tiebreak(b, [1, 2, 3, 4])
        wins = {frozenset(k): w for k, w in {
            (1, 2): 1, (1, 3): 1, (1, 4): 4, (2, 3): 2, (2, 4): 2, (3, 4): 3}.items()}
        while ready := pb.get_ready_matches(b):
            m = ready[0]
            b = pb.report_result(b, m.id, wins[frozenset((m.participant1_id, m.participant2_id))])
        assert [s.rank for s in pb.get_standings(b)] == [1, 1, 3, 3]
        b = self._win(pb.play_tiebreak(b, [3, 4]), 4, 3)
        assert [(s.participant_id, s.rank) for s in pb.get_standings(b)] == [
            (1, 1), (2, 1), (4, 3), (3, 4)]

    def test_refusals(self) -> None:
        pool = self._pool()
        for ids in ([1, 2], [2, 3], [2], [2, 3, 4, 9]):
            with pytest.raises(pb.ValidationError, match="level"):
                pb.play_tiebreak(pool, ids)
        with pytest.raises(pb.ValidationError, match="odd"):
            pb.play_tiebreak(pool, [2, 3, 4], best_of=2)
        with pytest.raises(pb.BracketStateError, match="nobody has tied"):
            pb.play_tiebreak(pb.generate_round_robin(make_participants(4)), [2, 3])
        with pytest.raises(pb.BracketStateError, match="round robin"):
            pb.play_tiebreak(pb.play_out(pb.generate_swiss(make_participants(4), rounds=2)), [2, 3])
        with pytest.raises(pb.BracketStateError, match="cancel_tiebreak"):
            pb.add_participant(pb.play_tiebreak(pool, [2, 3, 4]), pb.Participant(9, 9, "I"))
        drawn = pb.play_tiebreak(
            pb.play_out(pb.generate_round_robin(make_participants(2), points=pb.PointsSystem()),
                        lambda a, b: None), [1, 2])
        with pytest.raises(pb.InvalidResultError, match="tiebreak"):
            pb.report_draw(drawn, drawn.matches[-1].id)

    def test_cancelling(self) -> None:
        pool = self._pool()
        b = pb.play_tiebreak(pool, [2, 3, 4])
        back = pb.cancel_tiebreak(b)
        assert (back.matches, back.rounds, back.state) == (pool.matches, pool.rounds, pool.state)
        m = pb.get_ready_matches(b)[0]
        with pytest.raises(pb.BracketStateError, match="unwind"):
            pb.cancel_tiebreak(pb.report_result(b, m.id, m.participant1_id))
        with pytest.raises(pb.BracketStateError, match="no tiebreak"):
            pb.cancel_tiebreak(pool)

    def test_on_a_table_that_was_ended_early(self) -> None:
        b = pb.generate_round_robin(make_participants(4))
        ended = pb.end_bracket(b)
        assert [s.rank for s in pb.get_standings(ended)] == [1, 1, 1, 1]
        off = pb.play_tiebreak(ended, [1, 2, 3, 4])
        with pytest.raises(pb.BracketStateError, match="cancel_tiebreak"):
            pb.resume_bracket(off)
        done = self._win(off, 3, 1, 4, 2)
        pb.check_invariants(done)
        assert [s.participant_id for s in pb.get_standings(done)] == [3, 1, 4, 2]
        m = done.matches[-1]
        undone, _ = pb.unwind_result(done, m.id)
        assert pb.get_match(undone, m.id).status is pb.MatchStatus.READY
        with pytest.raises(pb.BracketStateError, match="ended early"):
            pb.report_result(done, done.matches[0].id, 1)
        assert pb.resume_bracket(pb.cancel_tiebreak(off)).matches == b.matches

    def test_ending_with_a_tiebreak_unplayed_comes_back(self) -> None:
        b = pb.play_tiebreak(self._pool(), [2, 3, 4])
        ended = pb.end_bracket(b)
        assert pb.is_complete(ended)
        assert pb.resume_bracket(ended).matches == b.matches
        assert pb.find_no_shows(b) == []

    def test_in_a_league_division(self) -> None:
        b = pb.play_out(pb.generate_league(make_participants(8), divisions=2), _ring(4, 5, 8))
        b = pb.play_tiebreak(b, [4, 5, 8])
        b = pb.play_out(b)
        pb.check_invariants(b)
        assert [s.participant_id for s in pb.division_standings(b, 0)] == [1, 4, 5, 8]

    def test_it_settles_the_cut(self) -> None:
        t = _play(_event(), pick=_ring(4, 5, 8))
        t.phases[0].brackets[0] = self._win(
            pb.play_tiebreak(t.phases[0].brackets[0], [4, 5, 8]), 5, 4, 8)
        assert set(_seeds(_cut(pb.draft_phase(t, "cut")))) == {1, 2, 3, 5}


class TestPoolByPool:
    @pytest.mark.parametrize("fmt", ["single_elim", "double_elim", "round_robin", "swiss", "league"])
    def test_same_bracket_as_waiting(self, fmt: str) -> None:
        config = {"rounds": 3} if fmt == "swiss" else {}
        early = pb.advance_phase(_event(16, 4, fmt=fmt, **config), "cut", early=True)
        assert not pb.get_ready_matches(_cut(early))
        for g in (2, 0, 3, 1):
            early = _same(pb.fill_phase(_play(early, g), "cut"))
            _cut(early)
        whole = pb.advance_phase(_play(_event(16, 4, fmt=fmt, **config)), "cut")
        a, b = _cut(early), _cut(whole)
        assert "awaiting" not in a.config
        assert (a.matches, a.participants, a.rounds, a.config) == (
            b.matches, b.participants, b.rounds, b.config)

    def test_two_pools_done_start_playing(self) -> None:
        t = _play(_event(16, 4), 0, 2)
        with pytest.raises(pb.BracketStateError, match="early=True"):
            pb.advance_phase(t, "cut")
        t = pb.advance_phase(t, "cut", early=True)
        cut = _cut(t)
        ready = pb.get_ready_matches(cut)
        assert ready and all(m.participant1_id > 0 and m.participant2_id > 0 for m in ready)
        assert any("pools G1#1" in p.name for p in cut.participants)
        m = ready[0]
        t.phases[1].brackets[0] = pb.report_result(cut, m.id, m.participant1_id)
        assert pb.fill_phase(t, "cut") is t
        t = pb.fill_phase(_play(t, 1, 3), "cut")
        kept = pb.get_match(_cut(t), m.id)
        assert kept.winner_id == m.participant1_id
        pb.play_out(_cut(t))

    def test_a_match_against_nobody_yet_cannot_be_reported(self) -> None:
        t = pb.advance_phase(_play(_event(), 0), "cut", early=True)
        for m in _cut(t).matches:
            if m.participant1_id is not None:
                with pytest.raises(pb.BracketStateError):
                    pb.report_result(_cut(t), m.id, m.participant1_id)

    def test_byes_are_passed_on(self) -> None:
        t = pb.advance_phase(_play(_event(12, 3), 0), "cut", early=True)
        t = pb.fill_phase(_play(t, 1, 2), "cut")
        whole = pb.advance_phase(_play(_event(12, 3)), "cut")
        assert _cut(t).matches == _cut(whole).matches

    def test_drafts_fill_too(self) -> None:
        t = pb.draft_phase(_play(_event(), 0), "cut", early=True)
        t = pb.fill_phase(_play(t, 1), "cut")
        assert t.phases[1].state is pb.BracketState.DRAFT
        assert _cut(pb.publish_phase(t, "cut")).matches == _cut(
            pb.advance_phase(_play(_event()), "cut")).matches

    def test_a_tie_holds_only_its_own_seat(self) -> None:
        t = pb.advance_phase(_play(_event(), pick=_ring(4, 5, 8)), "cut", early=True)
        assert sorted(p.id for p in _cut(t).participants if p.id > 0) == [1, 2, 3]
        assert pb.fill_phase(t, "cut") is t
        [tie] = pb.cutoff_ties(t, "cut")
        by_seed = pb.fill_phase(t, "cut", ties="seed")
        ruled = pb.fill_phase(pb.break_tie(t, "pools", [8, *(
            i for i in tie.participant_ids if i != 8)]), "cut")
        assert 4 in _seeds(_cut(by_seed)) and 8 in _seeds(_cut(ruled))

    def test_best_thirds_wait_for_the_last_pool(self) -> None:
        take = pb.top_of_each_group("pools", 2) + pb.best_of_place("pools", 3, 2)
        t = pb.advance_phase(_play(_event(12, 3, take=take), 0, 1), "cut", early=True)
        assert len(_cut(t).config["awaiting"]) == 4
        t = pb.fill_phase(_play(t, 2), "cut")
        assert len(_cut(t).config["awaiting"]) == 2  # the thirds are level
        assert "awaiting" not in _cut(pb.fill_phase(t, "cut", ties="seed")).config

    def test_the_other_pools_carry_on(self) -> None:
        t = pb.advance_phase(_play(_event(), 0), "cut", early=True)
        m = pb.get_ready_matches(t.phases[0].brackets[1])[0]
        t.phases[0].brackets[1] = pb.report_result(
            t.phases[0].brackets[1], m.id, m.participant1_id)
        assert pb.edit_changes_advancement(t, "pools", m.id, m.participant2_id, group=1) == []
        t = pb.edit_phase_result(t, "pools", m.id, m.participant2_id, group=1)
        t, _ = pb.unwind_phase_result(t, "pools", m.id, group=1)
        t = pb.end_phase(t, "pools")
        t = pb.resume_phase(t, "pools")
        t = pb.fill_phase(pb.end_phase(t, "pools"), "cut", ties="seed")
        assert "awaiting" not in _cut(t).config
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.resume_phase(t, "pools")

    def test_a_filled_seat_is_guarded(self) -> None:
        t = pb.advance_phase(_play(_event(), 0), "cut", early=True)
        m = next(m for m in t.phases[0].brackets[0].matches if m.winner_id == 4)
        assert pb.edit_changes_advancement(t, "pools", m.id, m.loser_id) == ["cut"]
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.edit_phase_result(t, "pools", m.id, m.loser_id)
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.unwind_phase_result(t, "pools", m.id)

    def test_withdrawals_in_a_pool_still_playing(self) -> None:
        t = pb.advance_phase(_play(_event(), 0), "cut", early=True)
        t, _ = pb.withdraw_participant(t, 2, FORFEIT)
        t = pb.fill_phase(_play(t, 1), "cut")
        assert set(_seeds(_cut(t))) == {1, 4, 3, 6}

    def test_a_pool_with_nobody_left_for_a_seat(self) -> None:
        t = pb.advance_phase(_play(_event(6, 2), 0), "cut", early=True)
        for pid in (2, 3):
            t, _ = pb.withdraw_participant(t, pid, FORFEIT)
        t = pb.fill_phase(t, "cut")
        cut = _cut(t)
        assert "awaiting" not in cut.config
        assert [p.id for p in cut.participants if p.withdrawn] == [2]
        gone = next(m for m in cut.matches if 2 in (m.participant1_id, m.participant2_id))
        assert (gone.advancement_type, gone.loser_id) == (pb.AdvancementType.FORFEIT, 2)
        assert pb.is_complete(pb.play_out(cut))

    def test_leaving_after_being_seated_does_not_shift_the_rest(self) -> None:
        t = pb.advance_phase(_play(_event(), pick=_ring(4, 5, 8)), "cut", early=True)
        t.phases[1].brackets[0], _ = pb.withdraw(_cut(t), 1, FORFEIT)
        next(p for p in t.participants if p.id == 1).withdrawn = True
        t = pb.fill_phase(t, "cut", ties="seed")
        assert set(_seeds(_cut(t))) == {1, 2, 3, 4}

    def test_ending(self) -> None:
        t = pb.advance_phase(_play(_event(), 0), "cut", early=True)
        with pytest.raises(pb.BracketStateError, match="waiting for players"):
            pb.end_phase(t, "cut")
        done = pb.end_tournament(t)
        assert {p.participant_id for p in pb.tournament_placements(done)} == set(range(1, 9))
        back = pb.resume_tournament(done)
        for phase, was in zip(back.phases, t.phases, strict=True):
            assert [(b.matches, b.state, b.config) for b in phase.brackets] == [
                (b.matches, b.state, b.config) for b in was.brackets]

    def test_refusals(self) -> None:
        overlap = pb.top_of_each_group("pools", 1) + pb.top("pools", 4)
        with pytest.raises(pb.ValidationError, match="two ways"):
            pb.draft_phase(_event(take=overlap), "cut", early=True)
        with pytest.raises(pb.ValidationError, match="new_seed_order"):
            pb.draft_phase(_event(), "cut", [1, 2], early=True)
        with pytest.raises(pb.ValidationError, match="choose opponents"):
            pb.draft_phase(
                _event(fmt="gauntlet", style="single", opponent_choice=True), "cut", early=True)

    def test_changes_name_only_what_moved(self) -> None:
        t = pb.advance_phase(_play(_event(16, 4), 0, 1, 2), "cut", early=True)
        after = pb.fill_phase(_play(pb.tournament_from_dict(pb.tournament_to_dict(t)), 3), "cut")
        ch = pb.tournament_changes(t, after).brackets[("cut", 0)]
        assert len(ch.participants_added) == len(ch.participants_removed) == 2
        assert not ch.matches_added and len(ch.matches_changed) == 2


class TestLatecomers:
    def test_takes_the_lowest_seeds_bye(self) -> None:
        b = pb.add_participant(pb.generate_single_elim(make_participants(6)), pb.Participant(7, 7, "G"))
        pb.check_invariants(b)
        m = next(m for m in b.matches if 7 in (m.participant1_id, m.participant2_id))
        assert 2 in (m.participant1_id, m.participant2_id) and m.status is pb.MatchStatus.READY
        assert pb.is_complete(pb.play_out(b))

    @pytest.mark.parametrize("build", [pb.generate_single_elim, pb.generate_double_elim])
    @pytest.mark.parametrize("n", [3, 5, 6, 7, 9, 11, 13])
    def test_until_the_byes_run_out(self, build: Any, n: int) -> None:
        rng = random.Random(n)
        for _ in range(12):
            b, entered = build(make_participants(n)), n
            for _ in range(20):
                ready = pb.get_ready_matches(b)
                if rng.random() < 0.4:
                    try:
                        b = pb.add_participant(b, pb.Participant(entered + 1, entered + 1, "New"))
                        entered += 1
                    except pb.BracketStateError:
                        pass
                elif ready:
                    m = rng.choice(ready)
                    b = pb.report_result(b, m.id, rng.choice((m.participant1_id, m.participant2_id)))
                pb.check_invariants(b)
            done = pb.play_out(b)
            pb.check_invariants(done)
            assert len(pb.get_placements(done)) == entered

    def test_a_full_field_matches_a_fresh_bracket(self) -> None:
        b = pb.generate_double_elim(make_participants(6))
        for i in (7, 8):
            b = pb.add_participant(b, pb.Participant(i, i, f"P{i}"))
        fresh = pb.generate_double_elim(make_participants(8))
        assert [(m.id, m.status, m.round_number, m.next_winner_match_id, m.next_loser_match_id)
                for m in b.matches] == [
            (m.id, m.status, m.round_number, m.next_winner_match_id, m.next_loser_match_id)
            for m in fresh.matches]
        assert [r.name for r in b.rounds] == [r.name for r in fresh.rounds]

    def test_nobody_is_lost_when_two_come_late(self) -> None:
        b = pb.generate_double_elim(make_participants(5))
        for i, against in ((6, 2), (7, 1)):
            b = pb.add_participant(b, pb.Participant(i, i, f"P{i}"), against=against)
            seated = {p for m in b.matches for p in (m.participant1_id, m.participant2_id)}
            assert seated >= set(range(1, i + 1))

    def test_a_bye_already_played_on_is_closed(self) -> None:
        b = pb.generate_single_elim(make_participants(3))
        m = next(m for m in b.matches if m.status is pb.MatchStatus.READY)
        b = pb.report_result(b, m.id, 2)
        still = pb.add_participant(b, pb.Participant(4, 4, "D"))  # the final hasn't started
        pb.check_invariants(still)
        final = pb.get_ready_matches(b)[0]
        with pytest.raises(pb.BracketStateError, match="no open bye"):
            pb.add_participant(pb.report_result(b, final.id, 1), pb.Participant(4, 4, "D"))

    def test_choosing_the_opponent(self) -> None:
        b = pb.generate_single_elim(make_participants(6))
        b = pb.add_participant(b, pb.Participant(7, 7, "G"), against=1)
        assert b.events[-1].data["against"] == 1
        with pytest.raises(pb.BracketStateError, match="3 has no open bye"):
            pb.add_participant(b, pb.Participant(8, 8, "H"), against=3)
        with pytest.raises(pb.BracketStateError, match="with_participants"):
            pb.add_participant(pb.generate_single_elim(make_participants(4)), pb.Participant(9, 9, "I"))
        with pytest.raises(pb.ValidationError, match="elimination"):
            pb.add_participant(
                pb.generate_round_robin(make_participants(4)), pb.Participant(9, 9, "I"), against=1)

    def test_into_a_tournament(self) -> None:
        t = pb.enter_participant(_event(), "pools", pb.Participant(9, 9, "Late"))
        assert t.participants[-1].id == 9
        assert [len(b.participants) for b in t.phases[0].brackets] == [4, 5]
        t = _play(_same(t), pick=lambda a, b: a if a.id == 9 or a.seed < b.seed else b)
        t = pb.advance_phase(t, "cut", ties="seed")
        assert len(_cut(t).participants) == 4
        with pytest.raises(pb.ValidationError, match="already in phase"):
            pb.enter_participant(t, "pools", pb.Participant(9, 9, "Late"))
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.enter_participant(t, "pools", pb.Participant(10, 10, "Later"))

    def test_into_a_later_phase(self) -> None:
        t = pb.advance_phase(_play(_event(12, 3)), "cut")
        t = pb.enter_participant(t, "cut", t.participants[11])
        assert _seeds(_cut(t))[-1] == 12 and len(t.participants) == 12
        with pytest.raises(pb.BracketStateError, match="new_seed_order"):
            pb.enter_participant(_event(), "cut", pb.Participant(9, 9, "Late"))


class TestComingBackAfterALatecomer:
    @pytest.mark.parametrize("policy", [VOID, pb.WithdrawalPolicy.EXPUNGE])
    @pytest.mark.parametrize("build", [pb.generate_round_robin, pb.generate_league])
    def test_nobody_is_booked_twice(self, build: Any, policy: Any) -> None:
        b, _ = pb.withdraw(build(make_participants(6)), 6, policy)
        b = pb.add_participant(b, pb.Participant(7, 7, "G"))
        kept = {m.id: (m.round_number, m.participant1_id, m.participant2_id) for m in b.matches
                if m.status is pb.MatchStatus.READY}
        b, _ = pb.reinstate(b, 6)
        pb.check_invariants(b)
        assert b.events[-1].data["moved"]
        assert kept.items() <= {
            m.id: (m.round_number, m.participant1_id, m.participant2_id) for m in b.matches
        }.items()
        assert sum(6 in (m.participant1_id, m.participant2_id) for m in b.matches) == 5
        assert pb.is_complete(pb.play_out(b))


class TestNobodyTurnedUp:
    def test_a_loss_for_both_in_a_table(self) -> None:
        b = pb.generate_round_robin(make_participants(4), points=pb.PointsSystem())
        m = b.matches[0]
        b = pb.report_double_forfeit(b, m.id)
        pb.check_invariants(b)
        table = {s.participant_id: s for s in pb.get_standings(b)}
        for pid in (m.participant1_id, m.participant2_id):
            assert (table[pid].losses, table[pid].wins, table[pid].points) == (1, 0, 0)
        assert "both forfeit" in str(b)
        assert pb.bracket_from_json(pb.bracket_to_json(b)) == b
        fixed, _ = pb.edit_result(b, m.id, m.participant1_id)
        assert fixed.matches[0].winner_id == m.participant1_id
        back, _ = pb.edit_result(fixed, m.id, None, "double_forfeit")
        assert back.matches == b.matches
        drawn, _ = pb.edit_result(b, m.id, None)
        assert drawn.matches[0].advancement_type is pb.AdvancementType.DRAW
        with pytest.raises(pb.InvalidResultError, match="no winner"):
            pb.edit_result(b, m.id, m.participant1_id, "double_forfeit")

    def test_the_next_opponent_gets_a_bye(self) -> None:
        b = pb.generate_single_elim(make_participants(4))
        first, second = pb.get_ready_matches(b)
        out = pb.report_double_forfeit(b, first.id)
        pb.check_invariants(out)
        done = pb.report_result(out, second.id, second.participant1_id)
        assert pb.get_winner(done).id == second.participant1_id
        pb.check_invariants(done)
        labels = {p.participant_id: p.position_label for p in pb.get_placements(done)}
        assert len(labels) == 4 and labels[second.participant1_id] == "1st"
        back, _ = pb.unwind_result(done, first.id)
        assert pb.get_match(back, first.id).status is pb.MatchStatus.READY
        assert pb.unwind_result(back, second.id)[0].matches == b.matches

    def test_nobody_wins_a_final_nobody_plays(self) -> None:
        b = pb.generate_single_elim(make_participants(2))
        b = pb.report_double_forfeit(b, b.matches[0].id)
        assert pb.is_complete(b) and pb.get_winner(b) is None
        assert [p.position_label for p in pb.get_placements(b)] == ["Top 2", "Top 2"]

    @pytest.mark.parametrize("n", [4, 5, 6, 8, 11])
    @pytest.mark.parametrize(
        "build", [pb.generate_single_elim, pb.generate_double_elim,
                  lambda p: pb.generate_gauntlet(p, style="single"),
                  lambda p: pb.generate_single_elim(p, third_place_match=True)])
    def test_anywhere_in_an_elimination(self, build: Any, n: int) -> None:
        rng = random.Random(n)
        for _ in range(40):
            start = b = build(make_participants(n))
            order: list[int] = []
            while ready := pb.get_ready_matches(b):
                m = rng.choice(ready)
                before = b
                if rng.random() < 0.35:
                    b = pb.report_double_forfeit(b, m.id)
                else:
                    b = pb.report_result(b, m.id, rng.choice((m.participant1_id, m.participant2_id)))
                order.append(m.id)
                pb.check_invariants(b)
                assert pb.unwind_result(b, m.id)[0].matches == before.matches
            assert pb.is_complete(b)
            assert sorted(p.participant_id for p in pb.get_placements(b)) == list(range(1, n + 1))
            for mid in order:  # undone oldest first, so each one cascades
                if pb.get_match(b, mid).advancement_type in pb.models.enums.PLAYED_RESULTS:
                    b, _ = pb.unwind_result(b, mid)
                    pb.check_invariants(b)
            assert b.matches == start.matches


class TestLeavingAnElimination:
    def test_a_waiting_finalist_who_leaves_forfeits(self) -> None:
        b = pb.generate_single_elim(make_participants(4))
        first, second = pb.get_ready_matches(b)
        b = pb.report_result(b, first.id, first.participant1_id)
        b, _ = pb.withdraw(b, first.participant1_id, FORFEIT)
        waiting = b
        b = pb.report_result(b, second.id, second.participant1_id)
        pb.check_invariants(b)
        assert pb.get_winner(b).id == second.participant1_id
        back, _ = pb.reinstate(b, first.participant1_id)
        [final] = pb.get_ready_matches(back)
        assert {final.participant1_id, final.participant2_id} == {
            first.participant1_id, second.participant1_id}
        assert not final.metadata
        assert pb.unwind_result(b, second.id)[0].matches == waiting.matches

    def test_voiding_is_refused(self) -> None:
        """It would leave the rest of the bracket waiting for nobody."""
        b = pb.generate_single_elim(make_participants(4))
        for ask in (pb.withdraw, pb.withdrawal_impact):
            with pytest.raises(pb.BracketStateError, match="FORFEIT_REMAINING"):
                ask(b, 1, VOID)

    def test_both_finalists_gone(self) -> None:
        b = pb.generate_single_elim(make_participants(4))
        first, second = pb.get_ready_matches(b)
        b = pb.report_result(b, first.id, first.participant1_id)
        b, _ = pb.withdraw(b, first.participant1_id, FORFEIT)
        b = pb.report_result(b, second.id, second.participant1_id)
        assert pb.is_complete(b)  # the final went to the second, who can leave too
        b, _ = pb.withdraw(b, second.participant1_id, FORFEIT)
        pb.check_invariants(b)
        assert pb.get_winner(b).id == second.participant1_id

    def test_dropping_into_the_losers_bracket_after_leaving(self) -> None:
        b = pb.generate_double_elim(make_participants(4))
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, m.participant1_id)
        losers = next(m for m in pb.get_ready_matches(b) if m.bracket_side is pb.BracketSide.LOSERS)
        b = pb.report_result(b, losers.id, losers.participant1_id)
        b, _ = pb.withdraw(b, 1, FORFEIT)  # forfeits the winners final, then the losers final
        pb.check_invariants(b)
        assert [m.metadata.get("conceded") for m in b.matches if m.loser_id == 1] == [None, True]
        back, _ = pb.reinstate(b, 1)
        assert pb.get_match(back, losers.id).winner_id == losers.participant1_id
        assert sorted(pb.get_ready_matches(back)[0].__dict__[k] for k in (
            "participant1_id", "participant2_id")) == [1, 2]

    def test_correcting_a_match_won_by_someone_who_has_left(self) -> None:
        b = pb.generate_single_elim(make_participants(4))
        m = pb.get_ready_matches(b)[0]
        b = pb.report_result(b, m.id, m.participant1_id)
        b, _ = pb.withdraw(b, m.participant1_id, FORFEIT)
        b, _ = pb.edit_result(b, m.id, m.participant2_id)
        assert pb.get_match(b, m.id).winner_id == m.participant2_id


def test_exports() -> None:
    for name in ("best_of_place", "break_tie", "cutoff_ties", "enter_participant", "fill_phase",
                 "set_phase_tiebreakers"):
        assert getattr(pb, name) is getattr(tn, name) and name in pb.__all__
