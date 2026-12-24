"""Points taken off a team, or given to it, by the organizer."""

import json
import random

import pybracket as pb
import pytest


def field(n):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def season(n=6, **options):
    return pb.play_out(pb.generate_league(field(n), **options))


def row(bracket, pid):
    return next(s for s in pb.get_standings(bracket) if s.participant_id == pid)


POINTS = {"points": pb.PointsSystem(win=3, draw=1, loss=0)}


def test_points_come_off_the_table_and_the_results_stay():
    league = season(**POINTS)
    docked = pb.adjust_points(league, 1, -4, reason="No-shows")
    before, after = row(league, 1), row(docked, 1)
    assert (before.rank, before.points) == (1, 15)
    assert (after.rank, after.points, after.wins) == (2, 11, before.wins)
    assert (after.adjustment, after.adjustment_reason) == (-4, "No-shows")
    assert row(docked, 2).adjustment == 0
    assert docked.matches == league.matches
    assert "T1 (-4)" in pb.render(docked)


def test_without_points_it_counts_in_wins():
    docked = pb.adjust_points(season(), 1, -2)
    first = row(docked, 1)
    assert first.wins == 5 and first.rank == 2  # level with 3, and beat them
    assert first.tiebreaker_scores["win_count"] == 3


def test_a_level_score_goes_to_the_next_tiebreaker():
    docked = pb.adjust_points(season(), 1, -1)
    assert row(docked, 1).rank == 1  # level with 2 on wins, and beat them


def test_calling_again_replaces_it_and_zero_takes_it_back():
    league = season(**POINTS)
    twice = pb.adjust_points(pb.adjust_points(league, 1, -4), 1, -4)
    assert row(twice, 1).points == 11
    back = pb.adjust_points(twice, 1, 0)
    assert pb.get_standings(back) == pb.get_standings(league)
    assert back.config == league.config
    assert [e.op for e in back.events[-3:]] == ["adjust_points"] * 3


def test_a_bonus_lifts_a_team():
    assert row(pb.adjust_points(season(**POINTS), 6, 20, reason="Bonus"), 6).rank == 1


def test_it_counts_in_a_division_a_conference_and_an_average():
    league = season(16, divisions=4, conferences=2, matchups=pb.Matchups(division=2))
    top = pb.division_standings(league, 0)[0].participant_id
    docked = pb.adjust_points(league, top, -20)
    assert pb.division_standings(docked, 0)[-1].participant_id == top
    assert pb.conference_standings(docked, 0)[-1].participant_id == top
    average = pb.adjust_points(season(rank_by="average", **POINTS), 1, -5)
    assert row(average, 1).tiebreaker_scores["acc:points:for"] == pytest.approx(10 / 5)


def test_it_survives_a_save_an_ending_and_a_rebuild():
    league = pb.adjust_points(pb.generate_league(field(6), **POINTS), 3, -2, reason="Late roster")
    loaded = pb.bracket_from_dict(json.loads(json.dumps(pb.bracket_to_dict(league))))
    assert loaded == league
    assert row(pb.with_home_away(league), 3).points == -2
    assert row(pb.reseed(league, [6, 5, 4, 3, 2, 1]), 3).points == -2
    smaller = pb.with_participants(league, [p for p in field(6) if p.id != 3])
    assert "adjustments" not in smaller.config
    ended = pb.adjust_points(pb.end_bracket(league), 1, -1)
    assert row(pb.resume_bracket(ended), 1).points == -1


def test_it_goes_and_comes_back_with_an_expunged_team():
    league = pb.adjust_points(pb.generate_league(field(6), **POINTS), 3, -2)
    out, _ = pb.withdraw(league, 3, "expunge")
    assert all(not s.adjustment for s in pb.get_standings(out))
    assert row(pb.reinstate(out, 3)[0], 3).points == -2


def test_swiss_pairings_go_by_results():
    rng = random.Random(1)
    swiss = pb.generate_swiss(field(8), rounds=3)
    docked = pb.adjust_points(swiss, 1, -5)
    pick = {}

    def winner(a, b):
        return pick.setdefault(frozenset((a.id, b.id)), rng.choice((a, b)))

    assert pb.play_out(swiss, winner).matches == pb.play_out(docked, winner).matches


def test_what_it_refuses():
    league = season()
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.adjust_points(league, 99, -1)
    with pytest.raises(pb.ValidationError):
        pb.adjust_points(league, 1, float("nan"))
    with pytest.raises(pb.BracketStateError, match="no table"):
        pb.adjust_points(pb.generate_single_elim(field(4)), 1, -1)


def event():
    t = pb.generate_tournament(field(8), [
        pb.PhaseSpec("season", "league", groups=2),
        pb.PhaseSpec("playoff", "single_elim", entrants=pb.Qualification(
            pb.top_of_each_group("season", 2))),
    ])
    t.phases[0].brackets[0] = pb.play_out(t.phases[0].brackets[0])
    return t


def test_in_a_tournament_it_changes_who_goes_through():
    t = event()
    top = pb.phase_results(t, "season", 0)[0].participant_id
    docked = pb.adjust_phase_points(t, "season", top, -9, reason="Ineligible player")
    got = [p.id for p in pb.draft_phase(docked, "playoff").phases[1].brackets[0].participants]
    assert top not in got and len(got) == 4
    assert docked.events[-1].op == "adjust_phase_points"


def test_in_a_tournament_it_cannot_change_a_playoff_already_drawn():
    t = pb.publish_phase(pb.draft_phase(event(), "playoff"), "playoff")
    top = pb.phase_results(t, "season", 0)[0].participant_id
    last = pb.phase_results(t, "season", 0)[-1].participant_id
    with pytest.raises(pb.BracketStateError, match="revert_phase"):
        pb.adjust_phase_points(t, "season", top, -9)
    assert pb.adjust_phase_points(t, "season", last, -1).phases[1] == t.phases[1]
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.adjust_phase_points(t, "season", 99, -1)
