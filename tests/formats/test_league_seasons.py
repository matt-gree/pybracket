"""Seasons built from options: who plays whom, when, and who hosts."""

from __future__ import annotations

import uuid
from collections import Counter
from itertools import pairwise
from typing import Any

import pybracket as pb
import pytest
from pybracket import Calendar, Matchups, Pick

from tests.conftest import make_participants


def _pairs(league: pb.Bracket) -> Counter[frozenset[Any]]:
    return Counter(frozenset((m.participant1_id, m.participant2_id)) for m in league.matches)


def _opponents(league: pb.Bracket, team: Any) -> list[Any]:
    row = next(t for t in pb.schedule_report(league).teams if t.participant_id == team)
    return list(row.opponents)


def _rounds_of(league: pb.Bracket, team: Any) -> list[int]:
    return [
        m.round_number for m in league.matches if team in (m.participant1_id, m.participant2_id)
    ]


# --- Who plays whom ---


@pytest.mark.parametrize("divisions", [1, 2, 3, 4])
@pytest.mark.parametrize("n", [8, 9, 11, 12, 15, 16, 20])
def test_a_set_number_of_matches_is_what_everyone_gets(n: int, divisions: int) -> None:
    least = -(-n // divisions) - 1
    for matches in range(max(least, 3), n):
        lg = pb.generate_league(
            make_participants(n), divisions=divisions, matchups=Matchups(matches=matches)
        )
        report = pb.schedule_report(lg)
        counts = [t.matches for t in report.teams]
        # With an odd number of places to fill, one team has to play one fewer.
        assert sum(matches - c for c in counts) == (n * matches) % 2, (matches, counts)
        # Smaller divisions have more interleague places than the others can fill, so some meet twice.
        assert max(_pairs(lg).values()) <= (1 if n % divisions == 0 else 2)
        assert all(abs(t.home - t.away) <= 1 for t in report.teams)
        assert not pb.bracket_violations(lg)


def test_interleague_against_equals_and_the_next_place_over() -> None:
    lg = pb.generate_league(
        make_participants(16), divisions=2, matchups=Matchups(others=Pick(2, by="closest"))
    )
    first, second = pb.league_divisions(lg)
    place = {t: i for roster in (first, second) for i, t in enumerate(roster)}
    for t in first:
        met = sorted(place[o] for o in _opponents(lg, t) if o in second)
        assert place[t] in met
        assert max(abs(p - place[t]) for p in met) == 1


def test_matchups_combine() -> None:
    lg = pb.generate_league(
        make_participants(12),
        divisions=2,
        matchups=Matchups(division=1, others=Pick(2, by="even"), always=[(1, 2)], never=[(3, 4)]),
    )
    met = _pairs(lg)
    assert met[frozenset((1, 2))] == 1
    assert met[frozenset((3, 4))] == 0


def test_a_draw_depends_only_on_its_seed() -> None:
    def season(seed: int) -> list[tuple[Any, ...]]:
        rules = Matchups(others=Pick(3, by="random"), seed=seed)
        lg = pb.generate_league(make_participants(16), divisions=2, matchups=rules)
        return [(m.round_number, m.participant1_id, m.participant2_id) for m in lg.matches]

    assert season(1) == season(1)
    assert season(1) != season(2)


def test_impossible_matchups_say_why() -> None:
    with pytest.raises(pb.ValidationError, match="matches=3"):
        pb.generate_league(
            make_participants(12), divisions=3, matchups=Matchups(division=2, matches=3)
        )
    with pytest.raises(pb.ValidationError, match="can't be done"):
        pb.generate_league(make_participants(8), divisions=2, matchups=Matchups(others=Pick(6)))


# --- When ---


@pytest.mark.parametrize("n", range(4, 21))
def test_a_round_robin_takes_no_longer_than_it_must(n: int) -> None:
    lg = pb.generate_league(make_participants(n))
    assert lg.rounds[-1].number == n - 1 + n % 2
    assert max(t.longest_run for t in pb.schedule_report(lg).teams) <= 2


def test_nobody_plays_in_a_round_they_cannot_make() -> None:
    away = {3: [1, 2], 5: [4], 8: [6]}
    lg = pb.generate_league(make_participants(10), calendar=Calendar(unavailable=away))
    for team, rounds in away.items():
        assert not set(_rounds_of(lg, team)) & set(rounds)
    assert set(_pairs(lg).values()) == {1}
    assert len(lg.matches) == 45


def test_off_rounds_and_fixed_matches_are_kept() -> None:
    calendar = Calendar(off_rounds=[4], fixed=[(2, 7, 1)])
    lg = pb.generate_league(make_participants(8), calendar=calendar)
    assert all(m.round_number != 4 for m in lg.matches)
    held = [m for m in lg.matches if {m.participant1_id, m.participant2_id} == {1, 7}]
    assert [(m.round_number, m.metadata["home_id"]) for m in held] == [(2, 7)]


@pytest.mark.parametrize(("where", "rounds"), [("start", {1, 2}), ("end", {8, 9}), ((3, 6), {3, 6})])
def test_interleague_rounds_go_where_they_are_put(where: Any, rounds: set[int]) -> None:
    lg = pb.generate_league(
        make_participants(16),
        divisions=2,
        matchups=Matchups(others=Pick(2)),
        calendar=Calendar(interleague=where),
    )
    between = {
        r.number for r in pb.league_schedule(lg) for f in r.fixtures if f.division is None
    }
    assert between == rounds


def test_more_than_one_match_a_round_makes_a_shorter_season() -> None:
    lg = pb.generate_league(make_participants(9), calendar=Calendar(per_round=2))
    assert lg.rounds[-1].number <= 5
    assert max(Counter((m.round_number, m.participant1_id) for m in lg.matches).values()) <= 2
    assert not pb.bracket_violations(lg)


def test_a_season_that_cannot_fit_is_refused() -> None:
    with pytest.raises(pb.ValidationError, match="round"):
        pb.generate_league(make_participants(8), calendar=Calendar(rounds=5))


def test_an_open_season_has_no_rounds_to_wait_for() -> None:
    lg = pb.generate_league(make_participants(6), calendar=Calendar(open=True))
    assert len(lg.matches) == 15
    assert {m.round_number for m in lg.matches} == {1}
    assert all(t.idle_rounds == () for t in pb.schedule_report(lg).teams)


# --- Home and away ---


@pytest.mark.parametrize("n", range(5, 21))
def test_a_home_and_away_season_is_even_for_everyone(n: int) -> None:
    lg = pb.generate_league(make_participants(n), double=True)
    hosts = Counter((m.metadata["home_id"], m.metadata["away_id"]) for m in lg.matches)
    assert set(hosts.values()) == {1}
    for t in pb.schedule_report(lg).teams:
        assert t.home == t.away
        assert t.longest_run <= 2


# --- The summary ---


def test_the_summary_counts_what_is_on_the_board() -> None:
    lg = pb.generate_league(make_participants(7))
    report = pb.schedule_report(lg)
    assert (report.matches, report.rounds) == (21, 7)
    for t in report.teams:
        assert t.matches == t.home + t.away == 6
        assert len(t.idle_rounds) == 1
        assert sorted([*t.opponents, t.participant_id]) == [1, 2, 3, 4, 5, 6, 7]
    assert report.notes == ()
    assert "21 matches over 7 rounds" in str(report)


def test_the_summary_points_out_a_lopsided_schedule() -> None:
    lg = pb.generate_league(
        make_participants(4), fixtures=[[(1, 2)], [(1, 3)], [(1, 4)], [(1, 2)]]
    )
    notes = " ".join(pb.schedule_report(lg).notes)
    assert "Home and away differ" in notes
    assert "Three or more in a row" in notes
    assert "more than 1 matches" in notes


def test_the_summary_leaves_out_home_and_away_when_they_do_not_matter() -> None:
    lg = pb.generate_league(make_participants(6), homes="none")
    assert "Home" not in str(pb.schedule_report(lg))


# --- Kept with the bracket ---


@pytest.mark.parametrize("ids", ["int", "uuid"])
def test_the_options_survive_saving_and_loading(ids: str) -> None:
    people = make_participants(12)
    if ids == "uuid":
        people = [
            pb.Participant(id=uuid.UUID(int=p.id), name=p.name, seed=p.seed) for p in people
        ]
    a, b, c, d = (p.id for p in people[:4])
    lg = pb.generate_league(
        people,
        divisions=2,
        matchups=Matchups(others=Pick(2, by="closest"), always=[(a, b)], never=[(c, d)]),
        calendar=Calendar(unavailable={a: [2]}, fixed=[(1, a, b)], label="Week"),
    )
    back = pb.bracket_from_json(pb.bracket_to_json(lg))
    assert back.config == lg.config
    assert back.matches == lg.matches


def test_consecutive_rounds_off_are_mentioned() -> None:
    lg = pb.generate_league(make_participants(4), fixtures=[[(1, 2), (3, 4)], [(1, 3)], [(3, 1)]])
    idle = {t.participant_id: t.idle_rounds for t in pb.schedule_report(lg).teams}
    assert idle[2] == (2, 3)
    assert any(b == a + 1 for a, b in pairwise(idle[2]))
    assert any("off two rounds running" in n for n in pb.schedule_report(lg).notes)
