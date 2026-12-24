"""Changing a season under way: moving a match, redrawing the rest, splitting the table."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pybracket as pb
import pytest
from pybracket import Bracket, Calendar, Matchups, Pick

from tests.conftest import make_participants


def _play(lg: Bracket, last: int) -> Bracket:
    """The better seed wins every match up to round ``last``."""
    for m in [m for m in lg.matches if m.round_number <= last and not m.winner_id]:
        lg = pb.report_result(lg, m.id, min(m.participant1_id, m.participant2_id))
    return lg


def _pairs(lg: Bracket) -> Counter[frozenset[Any]]:
    return Counter(frozenset((m.participant1_id, m.participant2_id)) for m in lg.matches)


def _plays(lg: Bracket, team: Any) -> list[int]:
    return sorted(
        m.round_number for m in lg.matches if team in (m.participant1_id, m.participant2_id)
    )


def _sound(lg: Bracket) -> None:
    assert not pb.bracket_violations(lg)
    assert pb.bracket_from_json(pb.bracket_to_json(lg)).config == lg.config


# --- postpone ---


def test_a_postponed_match_goes_to_the_next_round_both_are_free() -> None:
    lg = pb.generate_league(make_participants(7))
    m = lg.matches[0]
    moved = pb.postpone(lg, m.id)
    after = pb.get_match(moved, m.id)
    assert after.round_number > m.round_number
    assert after.metadata["home_id"] == m.metadata["home_id"]
    assert _pairs(moved) == _pairs(lg)
    _sound(moved)


def test_with_nobody_free_a_postponed_match_makes_a_round_at_the_end() -> None:
    lg = pb.generate_league(make_participants(6), calendar=Calendar(label="Week"))
    lg = pb.postpone(lg, lg.matches[0].id)
    assert [r.name for r in lg.rounds][-1] == "Week 6"
    _sound(lg)


def test_a_match_only_moves_to_a_round_both_teams_can_play() -> None:
    lg = pb.generate_league(make_participants(6), calendar=Calendar(unavailable={1: [7]}))
    m = next(m for m in lg.matches if 1 in (m.participant1_id, m.participant2_id))
    with pytest.raises(pb.ValidationError, match="can't play in round 7"):
        pb.postpone(lg, m.id, 7)
    # The league still knows this after an earlier change.
    lg = pb.postpone(lg, m.id, 8)
    with pytest.raises(pb.ValidationError, match="can't play in round 7"):
        pb.postpone(lg, m.id, 7)


def test_a_played_match_does_not_move() -> None:
    lg = _play(pb.generate_league(make_participants(4)), 1)
    with pytest.raises(pb.BracketStateError):
        pb.postpone(lg, lg.matches[0].id)


# --- reschedule ---


def test_the_rest_of_the_season_goes_around_a_new_break() -> None:
    lg = _play(pb.generate_league(make_participants(8)), 3)
    after = pb.reschedule(lg, from_round=4, calendar=Calendar(off_rounds=[5]))
    assert sorted(m.id for m in after.matches) == sorted(m.id for m in lg.matches)
    assert _pairs(after) == _pairs(lg)
    assert {m.round_number for m in after.matches} == {1, 2, 3, 4, 6, 7, 8}
    assert [m for m in after.matches if m.winner_id] == [m for m in lg.matches if m.winner_id]
    assert all(abs(t.home - t.away) <= 1 for t in pb.schedule_report(after).teams)
    _sound(after)


def test_doubling_up_finishes_a_season_sooner() -> None:
    lg = _play(pb.generate_league(make_participants(8)), 3)
    after = pb.reschedule(lg, from_round=4, calendar=Calendar(per_round=2))
    assert after.rounds[-1].number == 5
    _sound(after)


def test_matches_played_early_stay_where_they_are() -> None:
    lg = _play(pb.generate_league(make_participants(8)), 2)
    early = next(m for m in lg.matches if m.round_number == 6)
    lg = pb.report_result(lg, early.id, early.participant1_id)
    after = pb.reschedule(lg, from_round=3, calendar=Calendar(unavailable={8: [3]}))
    assert pb.get_match(after, early.id).round_number == 6
    assert 3 not in _plays(after, 8)
    _sound(after)


def test_a_season_too_short_for_what_is_left_is_refused() -> None:
    lg = _play(pb.generate_league(make_participants(8)), 3)
    with pytest.raises(pb.ValidationError, match="at most 2"):
        pb.reschedule(lg, from_round=4, calendar=Calendar(rounds=5))


def test_rescheduling_closes_the_gaps_a_withdrawal_leaves() -> None:
    lg = _play(pb.generate_league(make_participants(6)), 2)
    lg, _ = pb.withdraw(lg, 6, "forfeit_remaining")
    after = pb.reschedule(lg, from_round=3)
    assert after.rounds[-1].number <= lg.rounds[-1].number
    _sound(after)


def test_a_rescheduled_league_still_takes_a_late_entrant() -> None:
    rules = Matchups(others=Pick(1))
    lg = pb.generate_league(make_participants(8), divisions=2, matchups=rules)
    lg = pb.reschedule(lg, from_round=1, calendar=Calendar(off_rounds=[2]))
    after = pb.add_participant(lg, pb.Participant(id=9, name="Late", seed=9))
    assert len(_plays(after, 9)) >= 4
    assert 2 not in _plays(after, 9)
    _sound(after)


def test_an_empty_rest_of_the_season_ends_it_early() -> None:
    lg = _play(pb.generate_league(make_participants(6)), 3)
    short = pb.with_fixtures(lg, [], from_round=4)
    assert short.rounds[-1].number == 3
    assert {t.matches for t in pb.schedule_report(short).teams} == {3}
    _sound(short)


# --- split_league ---


@pytest.mark.parametrize(("n", "groups", "sizes"), [(12, 2, [6, 6]), (10, [4, 6], [4, 6]), (11, 2, [6, 5])])
def test_the_table_splits_and_each_part_plays_itself(n: int, groups: Any, sizes: list[int]) -> None:
    lg = pb.generate_league(make_participants(n))
    last = lg.rounds[-1].number
    lg = _play(lg, last)
    after = pb.split_league(lg, groups, from_round=last + 1)
    rosters = pb.league_divisions(after)
    assert [len(r) for r in rosters] == sizes
    assert rosters[0] == list(range(1, sizes[0] + 1))
    for m in after.matches[len(lg.matches) :]:
        assert any({m.participant1_id, m.participant2_id} <= set(r) for r in rosters)
    met = _pairs(after)
    assert all(met[frozenset((a, b))] == 2 for r in rosters for a in r for b in r if a < b)
    assert after.matches[: len(lg.matches)] == lg.matches
    # A return match is always at the other ground, so the totals can't be made quite even.
    assert max(abs(t.home - t.away) for t in pb.schedule_report(after).teams) <= 3
    _sound(after)


def test_a_split_replaces_what_was_still_to_play_but_not_unplayed_early_rounds() -> None:
    lg = _play(pb.generate_league(make_participants(8)), 4)
    after = pb.split_league(lg, from_round=5)
    assert len(after.matches) == 16 + 12
    with pytest.raises(pb.BracketStateError, match="haven't been played"):
        pb.split_league(pb.generate_league(make_participants(8)), from_round=3)


def test_groups_must_take_in_everyone() -> None:
    lg = pb.generate_league(make_participants(6))
    with pytest.raises(pb.ValidationError, match="can't be split"):
        pb.split_league(lg, [3, 2], from_round=1)


# --- next_season ---


def test_teams_move_between_divisions_for_the_next_season() -> None:
    divisions = [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12]]
    lg = pb.generate_league(make_participants(12), divisions=divisions)
    lg = _play(lg, lg.rounds[-1].number)
    teams, after = pb.next_season(lg, move=1)
    assert after == [[1, 2, 3, 5], [4, 6, 7, 9], [8, 10, 11, 12]]
    again = pb.generate_league(teams, divisions=after)
    assert pb.league_divisions(again) == after


def test_a_new_season_is_seeded_from_the_table() -> None:
    lg = pb.generate_league(make_participants(8), divisions=2)
    for m in lg.matches:
        lg = pb.report_result(lg, m.id, max(m.participant1_id, m.participant2_id))
    teams, divisions = pb.next_season(lg)
    assert [p.seed for p in teams] == list(range(1, 9))
    assert {p.id for p in teams[:2]} == {7, 8}
    assert [set(d) for d in divisions] == [set(d) for d in pb.league_divisions(lg)]


def test_promotion_needs_somewhere_to_go() -> None:
    lg = pb.generate_league(make_participants(6))
    with pytest.raises(pb.ValidationError, match="at least 2 divisions"):
        pb.next_season(lg, move=1)
