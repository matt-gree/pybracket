"""Series length by who is meeting: rivals, division matches, and keeping it as a season changes."""

import json

import pybracket as pb
import pytest


def field(n):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def season(**options):
    everyone = pb.Matchups(division=2, conference=1, others=1)
    options = {"divisions": 4, "conferences": 2, "matchups": everyone, **options}
    return pb.generate_league(field(16), **options)


def kinds(league):
    """Each match's divisions and what the league calls it, worked out separately."""
    of = {pid: d for d, roster in enumerate(pb.league_divisions(league)) for pid in roster}
    group = {d: c for c, ds in enumerate(pb.league_conferences(league)) for d in ds}
    for m in league.matches:
        a, b = of[m.participant1_id], of[m.participant2_id]
        kind = "division" if a == b else "conference" if group[a] == group[b] else "others"
        yield m, {a, b}, kind


def test_length_goes_by_kind_of_matchup():
    league = pb.set_best_of(season(), 1, matchup_overrides={"division": 5, "conference": 3})
    want = {"division": 5, "conference": 3, "others": 1}
    assert {m.best_of for m in league.matches} == {1, 3, 5}
    assert all(m.best_of == want[kind] for m, _, kind in kinds(league))
    assert not pb.bracket_violations(league)


def test_two_divisions_can_have_their_own_length():
    league = pb.set_best_of(season(), 3, matchup_overrides={"others": 1, (3, 0): 7, (1, 1): 5})
    for m, divisions, kind in kinds(league):
        want = 7 if divisions == {0, 3} else 5 if divisions == {1} else 1 if kind == "others" else 3
        assert m.best_of == want


def test_the_most_specific_wins():
    league = season()
    first = league.matches[0]
    pair = (first.participant2_id, first.participant1_id)
    league = pb.set_best_of(
        league, 1, {1: 3}, matchup_overrides={"division": 5}, pair_overrides={pair: 7}
    )
    for m, _, kind in kinds(league):
        rival = {m.participant1_id, m.participant2_id} == set(pair)
        by_kind = 5 if kind == "division" else 1
        assert m.best_of == (7 if rival else 3 if m.round_number == 1 else by_kind)


def test_rivals_in_a_round_robin():
    b = pb.set_best_of(pb.generate_round_robin(field(6), times=2), 3, pair_overrides={(1, 2): 5})
    long = [m for m in b.matches if m.best_of == 5]
    assert len(long) == 2 and all({m.participant1_id, m.participant2_id} == {1, 2} for m in long)


def test_a_planned_series_works_too():
    plan = pb.Series(3, games=("stars_on", "stars_off", "stars_on"))
    league = pb.set_best_of(season(), 1, matchup_overrides={"division": plan})
    assert all(m.game_plan == list(plan.games) for m, _, k in kinds(league) if k == "division")


def test_it_survives_a_save_and_every_rebuild():
    league = pb.set_best_of(
        season(), 1, matchup_overrides={"division": 5, (0, 2): 3}, pair_overrides={(1, 2): 7}
    )

    def check(b):
        for m, divisions, kind in kinds(b):
            rivals = {m.participant1_id, m.participant2_id} == {1, 2}
            want = 5 if kind == "division" else 3 if divisions == {0, 2} else 1
            assert m.best_of == (7 if rivals else want)

    check(league)
    loaded = pb.bracket_from_dict(json.loads(json.dumps(pb.bracket_to_dict(league))))
    assert loaded == league
    for b in (
        pb.with_calendar(loaded, pb.Calendar(off_rounds=[3])),
        pb.reseed(league, list(range(16, 0, -1))),
        pb.with_points(league, pb.PointsSystem(win=3, draw=1, loss=0)),
        pb.reschedule(league, from_round=2),
        pb.add_participant(league, pb.Participant(id=17, name="Late", seed=17)),
    ):
        check(b)
    smaller = pb.with_participants(league, field(16)[1:])
    assert "pairs" not in smaller.config["series"]


def half_played(league, rounds):
    for m in league.matches:
        if m.round_number <= rounds:
            league = pb.report_result(league, m.id, min(m.participant1_id, m.participant2_id))
    return league


def test_matches_made_mid_season_are_played_as_set():
    """These used to fall back to the length the league was generated with."""
    league = pb.set_best_of(pb.generate_league(field(8)), 3, {9: 7}, pair_overrides={(1, 2): 5})
    split = pb.split_league(half_played(league, 7), 2, from_round=8, times=2)
    new = [m for m in split.matches if m.round_number > 7]
    assert new
    for m in new:
        rivals = {m.participant1_id, m.participant2_id} == {1, 2}
        assert m.best_of == (5 if rivals else 7 if m.round_number == 9 else 3)
    assert next(r for r in split.rounds if r.number == 9).best_of == 7
    given = pb.with_fixtures(half_played(league, 6), [[(1, 2), (3, 4)]], from_round=7)
    assert [m.best_of for m in given.matches[-2:]] == [5, 3]


def test_splitting_the_league_makes_new_divisions():
    league = pb.set_best_of(
        pb.generate_league(field(8), divisions=2), 1,
        matchup_overrides={"division": 3, (0, 0): 7},
    )
    last = max(m.round_number for m in league.matches)
    split = pb.split_league(half_played(league, last), 2, from_round=last + 1)
    assert {m.best_of for m in split.matches if m.round_number > last} == {3}


def test_a_series_already_begun_is_not_changed():
    league = half_played(season(), 1)
    with pytest.raises(pb.BracketStateError, match="already begun"):
        pb.set_best_of(league, 1, matchup_overrides={"division": 5, "conference": 5, "others": 5})


@pytest.mark.parametrize("options, why", [
    ({"matchup_overrides": {"rivals": 5}}, "matchup_overrides keys"),
    ({"matchup_overrides": {(0, 4): 5}}, "from 0 to 3"),
    ({"matchup_overrides": {"division": 2}}, "even best_of"),
    ({"pair_overrides": {(1, 99): 5}}, "two participants"),
    ({"pair_overrides": {(1, 1): 5}}, "two participants"),
])
def test_what_it_refuses(options, why):
    with pytest.raises(pb.ValidationError, match=why):
        pb.set_best_of(season(), 1, **options)


def test_only_where_it_is_known_who_meets():
    with pytest.raises(pb.ValidationError, match="nobody knows yet"):
        pb.set_best_of(pb.generate_double_elim(field(8)), 1, pair_overrides={(1, 2): 3})
    with pytest.raises(pb.ValidationError, match="for a league"):
        pb.set_best_of(pb.generate_round_robin(field(8)), 1, matchup_overrides={"division": 3})
