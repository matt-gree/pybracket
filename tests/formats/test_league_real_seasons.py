"""Seasons real leagues play, which a schedule has to get right in every way at once."""

from collections import Counter

import pybracket as pb
import pytest
from pybracket import Calendar, Matchups, Pick
from pybracket.scheduling.runs import break_up_runs

NFL = {(0, 1): 1, (2, 3): 1, (4, 5): 1, (6, 7): 1, (0, 4): 1, (1, 5): 1, (2, 6): 1, (3, 7): 1}
SEASONS = {
    # name: teams, options, matches each, rounds
    "Premier League": (20, {"double": True}, 38, 38),
    "Scottish, three times round": (12, {"matchups": Matchups(division=3)}, 33, 33),
    "NFL": (32, {"divisions": 8, "conferences": 2, "calendar": Calendar(rounds=18),
                 "matchups": Matchups(division=2, conference=Pick(2), others=0, matches=17,
                                      between=NFL)}, 17, 18),
    "Champions League": (36, {"matchups": Matchups(division=Pick(8, by="tiers", tiers=4))}, 8, 8),
    "IPL": (10, {"divisions": 2, "matchups": Matchups(matches=14)}, 14, 14),
    "AFL": (18, {"matchups": Matchups(matches=23)}, 23, 23),
    "NRL, 17 teams": (17, {"matchups": Matchups(matches=24), "calendar": Calendar(rounds=27)},
                      24, 27),
    "Fantasy football": (12, {"divisions": 2, "matchups": Matchups(matches=14)}, 14, 14),
    "WNBA": (12, {"divisions": 2, "matchups": Matchups(matches=40)}, 40, 40),
    "six divisions": (30, {"divisions": 6, "conferences": 2,
                           "matchups": Matchups(division=2, conference=1, others=Pick(2))}, 20, 20),
}


@pytest.mark.parametrize("name", SEASONS)
def test_a_real_season(name):
    teams, options, matches, rounds = SEASONS[name]
    league = pb.generate_league(
        [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, teams + 1)], **options
    )
    report = pb.schedule_report(league)
    assert not pb.bracket_violations(league)
    assert {t.matches for t in report.teams} == {matches}
    assert max(m.round_number for m in league.matches) <= rounds
    assert max(abs(t.home - t.away) for t in report.teams) <= 1
    assert max(t.longest_run for t in report.teams) <= 2
    twice = Counter(
        (m.round_number, pid) for m in league.matches for pid in (m.participant1_id, m.participant2_id)
    )
    assert set(twice.values()) == {1}


def test_an_uneven_start_is_levelled():
    """Everybody hosting whoever comes first in the list is as lopsided as hosts can be."""
    teams, matches = 10, []
    for r in range(teams - 1):
        ring = [0, *((r + i) % (teams - 1) + 1 for i in range(teams - 1))]
        matches += [(min(p), max(p), r) for p in zip(ring[:5], ring[:4:-1], strict=True)]
    hosts = break_up_runs(matches, [a for a, _, _ in matches], ())
    count = Counter(hosts)
    assert set(count.values()) == {4, 5}
    for t in range(teams):
        row = [h == t for (a, b, _), h in zip(matches, hosts, strict=True) if t in (a, b)]
        assert all(len(set(row[i : i + 3])) == 2 for i in range(len(row) - 2))


def test_a_host_already_decided_stays():
    matches = [(a, b, r) for r, (a, b) in enumerate([(1, 2), (1, 3), (1, 4), (2, 3), (2, 4), (3, 4)])]
    hosts = break_up_runs(matches, [a for a, _, _ in matches], {0, 1})
    assert hosts[:2] == [1, 1] and hosts[2] == 4
