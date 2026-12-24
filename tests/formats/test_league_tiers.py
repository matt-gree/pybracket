"""Tiers, conferences, rules between chosen divisions, and exact numbers of meetings."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pybracket as pb
import pytest
from pybracket import Calendar, Matchups, Pick

from tests.conftest import make_participants


def _met(league: pb.Bracket) -> Counter[tuple[Any, Any]]:
    return Counter(
        (min(m.participant1_id, m.participant2_id), max(m.participant1_id, m.participant2_id))
        for m in league.matches
    )


def _between(league: pb.Bracket, a: int, b: int) -> list[int]:
    """How often each pair of teams from two divisions (or within one) meets."""
    rosters, met = pb.league_divisions(league), _met(league)
    pairs = {(min(x, y), max(x, y)) for x in rosters[a] for y in rosters[b] if x != y}
    return [met[pair] for pair in sorted(pairs)]


def _play(league: pb.Bracket, winner: Any = min) -> pb.Bracket:
    for m in list(league.matches):
        league = pb.report_result(league, m.id, winner(m.participant1_id, m.participant2_id))
    return league


# --- Tiers ---


def test_the_best_seeds_make_the_top_tier() -> None:
    lg = pb.generate_league(make_participants(11), divisions=3, tiered=True)
    assert pb.league_divisions(lg) == [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11]]
    assert pb.league_places(lg) == {i: i for i in range(1, 12)}


def test_equal_divisions_each_have_a_first_place() -> None:
    lg = pb.generate_league(make_participants(8), divisions=2)
    assert Counter(pb.league_places(lg).values()) == {1: 2, 2: 2, 3: 2, 4: 2}


def test_each_tier_can_play_its_own_number_of_times() -> None:
    lg = pb.generate_league(
        make_participants(12),
        divisions=2,
        tiered=True,
        matchups=Matchups(between={(0, 0): 3, (1, 1): 1, (0, 1): Pick(2)}),
    )
    assert set(_between(lg, 0, 0)) == {3}
    assert set(_between(lg, 1, 1)) == {1}
    assert sum(_between(lg, 0, 1)) == 12
    assert [t.matches for t in pb.schedule_report(lg).teams] == [17] * 6 + [7] * 6


def test_uneven_tiers_share_the_crossover_matches_out() -> None:
    lg = pb.generate_league(
        make_participants(12),
        divisions=[[1, 2, 3, 4], [5, 6, 7, 8, 9, 10, 11, 12]],
        tiered=True,
        matchups=Matchups(between={(1, 0): Pick(1)}),  # each lower team plays up once
    )
    assert [t.matches for t in pb.schedule_report(lg).teams] == [3 + 2] * 4 + [7 + 1] * 8


def test_only_teams_near_the_border_cross_it() -> None:
    lg = pb.generate_league(
        make_participants(8),
        divisions=2,
        tiered=True,
        matchups=Matchups(between={(0, 1): Pick(1, within=2)}),
    )
    across = {pair for pair in _met(lg) if pair[0] <= 4 < pair[1]}
    assert across and all(b - a <= 2 for a, b in across)
    # The rest had nobody in reach, which the summary says.
    assert any("1 fewer than 4" in note for note in pb.schedule_report(lg).notes)


def test_teams_move_between_tiers_and_stay_in_order() -> None:
    lg = _play(pb.generate_league(make_participants(8), divisions=2, tiered=True))
    teams, divisions = pb.next_season(lg)
    assert divisions == [[1, 2, 3, 4], [5, 6, 7, 8]]
    assert [p.id for p in teams] == list(range(1, 9))
    teams, divisions = pb.next_season(lg, move=1)
    assert divisions == [[1, 2, 3, 5], [4, 6, 7, 8]]
    again = pb.generate_league(teams, divisions=divisions, tiered=True)
    assert pb.league_places(again)[5] == 4


def test_a_split_season_makes_tiers() -> None:
    lg = pb.generate_league(make_participants(6))
    for m in list(lg.matches):
        lg = pb.report_result(lg, m.id, min(m.participant1_id, m.participant2_id))
    lg = pb.split_league(lg, 2, from_round=6)
    # The bottom group's best can finish with more wins than the top group's worst, but not above.
    for m in [m for m in lg.matches if m.status is pb.MatchStatus.READY]:
        lg = pb.report_result(lg, m.id, max(m.participant1_id, m.participant2_id))
    teams, _ = pb.next_season(lg)
    assert {p.id for p in teams[:3]} == {1, 2, 3}


def test_a_newcomer_starts_in_the_bottom_tier() -> None:
    lg = pb.generate_league(
        make_participants(8),
        divisions=[[1, 2, 3], [4, 5, 6, 7, 8]],
        tiered=True,
        matchups=Matchups(between={(1, 1): 2, (0, 1): Pick(1)}),
    )
    first = lg.matches[0]
    lg = pb.report_result(lg, first.id, first.participant1_id)
    lg = pb.add_participant(lg, pb.Participant(id=9, name="New", seed=9))
    assert 9 in pb.league_divisions(lg)[1]
    assert all(_met(lg)[t, 9] == 2 for t in (4, 5, 6, 7, 8))
    assert not pb.bracket_violations(lg)


def test_one_division_has_no_tiers() -> None:
    with pytest.raises(pb.ValidationError, match="at least 2 divisions"):
        pb.generate_league(make_participants(8), tiered=True)


def test_a_lower_tiers_winner_finishes_below_the_top_tier() -> None:
    t = pb.generate_tournament(
        make_participants(8), [pb.PhaseSpec("season", "league", groups=2, config={"tiered": True})]
    )
    t.phases[0].brackets[0] = pb.play_out(t.phases[0].brackets[0])
    assert [p.participant_id for p in pb.tournament_placements(t)] == list(range(1, 9))


# --- Exact numbers of meetings ---


def test_a_season_can_be_set_pair_by_pair() -> None:
    wanted = {(1, 2): 5, (1, 3): 2, (2, 4): 1, (3, 4): 3}
    lg = pb.generate_league(
        make_participants(4), matchups=Matchups(division=0, exactly=wanted)
    )
    assert _met(lg) == wanted
    assert len(lg.rounds) == 7  # what the busiest team needs


def test_exact_meetings_change_only_that_pair() -> None:
    lg = pb.generate_league(make_participants(6), matchups=Matchups(exactly={(1, 2): 4, (3, 4): 0}))
    met = _met(lg)
    assert met.pop((1, 2)) == 4
    assert (3, 4) not in met
    assert set(met.values()) == {1} and len(met) == 13


@pytest.mark.parametrize(("n", "matches"), [(12, 6), (10, 9), (8, 10)])
def test_exact_meetings_count_towards_the_number_of_matches(n: int, matches: int) -> None:
    lg = pb.generate_league(
        make_participants(n), matchups=Matchups(matches=matches, exactly={(1, 2): 3})
    )
    assert _met(lg)[1, 2] == 3
    assert {t.matches for t in pb.schedule_report(lg).teams} == {matches}


@pytest.mark.parametrize(
    ("options", "why"),
    [
        ({"exactly": {(1, 2): 1}, "never": [(2, 1)]}, "never"),
        ({"exactly": {(1, 2): 0}, "always": [(2, 1)]}, "always"),
        ({"exactly": [(1, 2, 1), (2, 1, 3)]}, "twice"),
        ({"exactly": {(1, 2): -1}}, "0 or more"),
        ({"between": {(0, 1): 1, (1, 0): 2}}, "twice"),
        ({"between": {("top", "bottom"): 1}}, "numbered from 0"),
    ],
)
def test_rules_that_contradict_are_refused(options: dict[str, Any], why: str) -> None:
    with pytest.raises(pb.ValidationError, match=why):
        Matchups(**options)


def test_rules_about_nobody_are_refused() -> None:
    with pytest.raises(pb.ValidationError, match="names division 2"):
        pb.generate_league(
            make_participants(8), divisions=2, matchups=Matchups(between={(0, 2): 1})
        )
    with pytest.raises(pb.ValidationError, match="99"):
        pb.generate_league(make_participants(8), matchups=Matchups(exactly={(1, 99): 1}))
    with pytest.raises(pb.ValidationError, match="2 fixed matches"):
        pb.generate_league(
            make_participants(8),
            matchups=Matchups(exactly={(1, 2): 1}),
            calendar=Calendar(fixed=[(1, 1, 2), (3, 2, 1)]),
        )


@pytest.mark.parametrize("tiered", [False, True])
def test_the_rules_survive_saving_and_a_new_seeding(tiered: bool) -> None:
    lg = pb.generate_league(
        make_participants(8),
        divisions=2,
        tiered=tiered,
        rank_by="average",
        matchups=Matchups(between={(0, 0): 2, (0, 1): Pick(1)}, exactly={(1, 8): 3}),
    )
    loaded = pb.bracket_from_dict(json.loads(json.dumps(pb.bracket_to_dict(lg))))
    assert loaded.config == lg.config
    again = pb.reseed(loaded, list(range(8, 0, -1)))
    assert _met(again)[1, 8] == 3
    assert again.config["rank_by"] == "average"
    assert pb.league_divisions(again)[0] == ([8, 7, 6, 5] if tiered else [8, 5, 4, 1])


# --- Conferences ---


def test_an_nfl_season() -> None:
    """Division twice, one division of each conference in full, your equals elsewhere in yours, and
    a 17th against the other conference."""
    rota = {(0, 1): 1, (2, 3): 1, (4, 5): 1, (6, 7): 1, (0, 4): 1, (1, 5): 1, (2, 6): 1, (3, 7): 1}
    lg = pb.generate_league(
        make_participants(32),
        divisions=8,
        conferences=2,
        matchups=Matchups(division=2, conference=Pick(2), between=rota, matches=17),
        calendar=Calendar(label="Week"),
    )
    report = pb.schedule_report(lg)
    assert {t.matches for t in report.teams} == {17}
    assert report.rounds == 17
    assert set(_between(lg, 0, 0)) == {2}
    assert set(_between(lg, 0, 1)) == set(_between(lg, 0, 4)) == {1}
    assert sum(_between(lg, 0, 2)) == sum(_between(lg, 0, 3)) == 4
    assert max(t.longest_run for t in report.teams) == 2


def test_each_conference_has_a_table() -> None:
    lg = _play(
        pb.generate_league(
            make_participants(16), divisions=4, conferences=2, matchups=Matchups(conference=1)
        )
    )
    assert pb.league_conferences(lg) == [[0, 1], [2, 3]]
    rosters = pb.league_divisions(lg)
    table = pb.conference_standings(lg, 1)
    assert {s.participant_id for s in table} == {*rosters[2], *rosters[3]}
    assert [s.participant_id for s in table] == sorted(s.participant_id for s in table)
    with pytest.raises(pb.ValidationError, match="No conference 2"):
        pb.conference_standings(lg, 2)


def test_each_conference_has_its_own_tiers() -> None:
    lg = pb.generate_league(make_participants(16), divisions=4, conferences=2, tiered=True)
    rosters = pb.league_divisions(lg)
    assert {*rosters[0], *rosters[2]} == set(range(1, 9))
    _, moved = pb.next_season(_play(lg), move=1)
    # Up and down within a conference, never across.
    assert {*moved[0], *moved[1]} == {*rosters[0], *rosters[1]}
    assert moved[0] == [*rosters[0][:3], rosters[1][0]]


# --- Tables where some play more ---


def test_a_table_can_rank_on_each_match_played() -> None:
    options: dict[str, Any] = {"matchups": Matchups(exactly={(3, 4): 6})}
    totals = _play(pb.generate_league(make_participants(4), **options))
    # 3 beats 4 six times over, and so has more wins than 1, who won every match.
    assert pb.get_standings(totals)[0].participant_id == 3
    assert any("rank_by" in note for note in pb.schedule_report(totals).notes)
    average = _play(pb.generate_league(make_participants(4), rank_by="average", **options))
    assert pb.get_standings(average)[0].participant_id == 1
    assert not any("rank_by" in note for note in pb.schedule_report(average).notes)
    with pytest.raises(pb.ValidationError, match="rank_by"):
        pb.generate_league(make_participants(4), rank_by="mean")


# --- Home and away ---


@pytest.mark.parametrize(
    ("n", "divisions", "matchups"),
    [
        (16, 4, Matchups(division=2, conference=1, others=Pick(2))),
        (24, 8, Matchups(division=2, others=1)),
        (32, 8, Matchups(division=2, conference=Pick(2))),
    ],
)
def test_nobody_has_three_in_a_row_in_a_conference_season(
    n: int, divisions: int, matchups: Matchups
) -> None:
    lg = pb.generate_league(
        make_participants(n), divisions=divisions, conferences=2, matchups=matchups
    )
    teams = pb.schedule_report(lg).teams
    assert max(t.longest_run for t in teams) == 2
    assert all(t.home == t.away for t in teams)
    # Whoever meets again swaps venues.
    hosts: dict[frozenset[Any], list[Any]] = {}
    for m in sorted(lg.matches, key=lambda m: m.round_number):
        pair = frozenset((m.participant1_id, m.participant2_id))
        hosts.setdefault(pair, []).append(m.metadata["home_id"])
    assert all(len(set(h)) == 2 for h in hosts.values() if len(h) == 2)
    assert not pb.bracket_violations(lg)


def test_breaking_up_runs_leaves_fixed_rounds_alone() -> None:
    options: dict[str, Any] = {
        "divisions": 4,
        "conferences": 2,
        "matchups": Matchups(division=2, conference=1, others=Pick(2)),
    }
    calendar = Calendar(fixed=[(5, 1, 8)], unavailable={2: [3], 7: [6]}, off_rounds=[4])
    lg = pb.generate_league(make_participants(16), calendar=calendar, **options)
    at = {(m.round_number, m.participant1_id, m.participant2_id) for m in lg.matches}
    assert (5, 1, 8) in at
    assert not [a for a in at if a[0] == 4 or (a[0] == 3 and 2 in a[1:]) or (a[0] == 6 and 7 in a[1:])]
