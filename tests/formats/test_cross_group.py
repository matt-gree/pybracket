"""Divisions the organizer picks, and leagues played only across them (Triple Play).

Triple Play: six players, two TO-chosen sides of three. Each player on one side plays each
player on the other, nine games, and nobody plays their own side.
"""

from __future__ import annotations

from collections import Counter

import pybracket as pb
import pytest
from pybracket import CrossDivision

from tests.helpers import make_participants, simulate

SIDES = [[1, 4, 6], [2, 3, 5]]  # not what snake seeding would deal ([1, 4, 5], [2, 3, 6])


def _triple_play(**kw: object) -> pb.Bracket:
    return pb.generate_league(
        make_participants(6),
        divisions=SIDES,
        intra_division=False,
        cross_division=CrossDivision(pairing="round_robin"),
        **kw,  # type: ignore[arg-type]
    )


def _pairs(b: pb.Bracket) -> set[frozenset[int]]:
    return {frozenset((m.participant1_id, m.participant2_id)) for m in b.matches}


def test_every_player_meets_every_player_on_the_other_side() -> None:
    b = _triple_play()
    assert _pairs(b) == {frozenset((a, c)) for a in SIDES[0] for c in SIDES[1]}
    assert len(b.matches) == 9
    assert all(m.metadata["division"] is None for m in b.matches)


def test_nine_games_in_three_matchweeks_nobody_twice_a_week() -> None:
    b = _triple_play()
    assert len(b.rounds) == 3
    for r in b.rounds:
        players = [
            pid for mid in r.match_ids for pid in (pb.get_match(b, mid).participant1_id,
                                                   pb.get_match(b, mid).participant2_id)
        ]
        assert sorted(players) == [1, 2, 3, 4, 5, 6]
    pb.check_invariants(b)


def test_home_and_away_are_balanced() -> None:
    b = _triple_play()
    home = Counter(m.metadata["home_id"] for m in b.matches)
    assert all(1 <= home[pid] <= 2 for pid in range(1, 7))


def test_the_sides_are_the_organizers() -> None:
    b = _triple_play()
    assert pb.league_divisions(b) == SIDES
    played = simulate(b)
    assert {s.participant_id for s in pb.division_standings(played, 0)} == set(SIDES[0])


def test_unequal_sides() -> None:
    b = pb.generate_league(
        make_participants(5),
        divisions=[[1, 2], [3, 4, 5]],
        intra_division=False,
        cross_division=CrossDivision(pairing="round_robin"),
    )
    assert len(b.matches) == 6
    assert len(b.rounds) == 3
    pb.check_invariants(simulate(b))


def test_three_sides_play_only_across() -> None:
    b = pb.generate_league(
        make_participants(6),
        divisions=[[1, 2], [3, 4], [5, 6]],
        intra_division=False,
        cross_division=CrossDivision(pairing="round_robin"),
    )
    assert len(b.matches) == 12
    assert all(m.metadata["division"] is None for m in b.matches)
    pb.check_invariants(simulate(b))


def test_twice_round_with_venues_swapped() -> None:
    b = pb.generate_league(
        make_participants(6),
        divisions=SIDES,
        intra_division=False,
        cross_division=CrossDivision(pairing="round_robin", repeat_home_away=True),
    )
    assert len(b.matches) == 18
    assert len(b.rounds) == 6
    legs = Counter((m.metadata["home_id"], m.metadata["away_id"]) for m in b.matches)
    assert all(n == 1 for n in legs.values())


def test_explicit_divisions_with_play_inside_them_too() -> None:
    b = pb.generate_league(make_participants(6), divisions=SIDES)
    assert pb.league_divisions(b) == SIDES
    assert all(m.metadata["division"] in (0, 1) for m in b.matches)
    assert len(b.matches) == 6


@pytest.mark.parametrize(
    ("divisions", "message"),
    [
        ([[1, 2, 3], [4, 5]], "leave out"),
        ([[1, 2, 3], [3, 4, 5, 6]], "more than once"),
        ([[1, 2, 3], [4, 5, 99]], "unknown"),
        ([[1], [2, 3, 4, 5, 6]], "at least two"),
        ([], "at least one"),
    ],
)
def test_bad_divisions_are_refused(divisions: list[list[int]], message: str) -> None:
    with pytest.raises(pb.ValidationError, match=message):
        pb.generate_league(make_participants(6), divisions=divisions)


def test_cross_only_needs_something_to_play() -> None:
    with pytest.raises(pb.ValidationError, match="needs a cross_division"):
        pb.generate_league(make_participants(6), divisions=SIDES, intra_division=False)


def test_rebuilds_keep_the_chosen_sides() -> None:
    b = _triple_play()
    for rebuilt in (
        pb.with_points(b, pb.PointsSystem()),
        pb.reseed(b, [6, 5, 4, 3, 2, 1]),
        pb.with_best_of(b, 3),
    ):
        assert [set(d) for d in pb.league_divisions(rebuilt)] == [set(s) for s in SIDES]
        assert _pairs(rebuilt) == _pairs(b)
        assert rebuilt.config["intra_division"] is False


def test_a_new_entrant_needs_a_side() -> None:
    b = _triple_play(state=pb.BracketState.DRAFT)
    with pytest.raises(pb.ValidationError, match="chosen by hand"):
        pb.with_participants(b, make_participants(7))
    fewer = pb.with_participants(b, make_participants(5))  # 6 scratches
    assert pb.league_divisions(fewer) == [[1, 4], [2, 3, 5]]


def test_it_survives_a_save() -> None:
    b = _triple_play()
    again = pb.bracket_from_json(pb.bracket_to_json(b))
    assert again == b
    assert pb.reseed(again, [1, 2, 3, 4, 5, 6]).config["explicit_divisions"] is True


def test_triple_play_as_two_teams_is_one_nine_game_match() -> None:
    """The other shape (scoping Q13): sides registered as participants, all nine games played."""
    sides = [pb.Participant("A", 1, "Side A"), pb.Participant("B", 2, "Side B")]
    b = pb.set_best_of(pb.generate_round_robin(sides), pb.Series(9, play_all=True))
    m = pb.get_ready_matches(b)[0]
    for winner in "AAAAABBBB":
        b = pb.report_game(b, m.id, winner)
    assert pb.get_winner(b).id == "A"
