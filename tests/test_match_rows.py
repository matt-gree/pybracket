"""``match_rows``: the flat, stable view of a bracket for a database table."""

from __future__ import annotations

import json
from dataclasses import asdict, fields

import pybracket as pb
import pytest

from tests.helpers import make_participants


def test_a_row() -> None:
    b = pb.set_best_of(
        pb.generate_double_elim(make_participants(4)), pb.Series(3, games=("off", "on", "big"))
    )
    b = pb.report_game(b, 1, 4, mode="on")
    row = pb.match_rows(b)[0]
    assert asdict(row) == {
        "phase": None, "group": None, "match_id": 1, "side": "winners", "round_number": 1,
        "round_name": "Winners Semifinals", "status": "ready",
        "participant1_id": 1, "participant2_id": 4, "winner_id": None, "loser_id": None,
        "advancement_type": None, "best_of": 3, "games_won1": 0, "games_won2": 1,
        "modes_left": ("off", "big"),
        "next_winner_match_id": 3, "next_loser_match_id": 4, "decided_in": None,
    }
    json.dumps(asdict(row))


def test_the_columns_are_a_contract() -> None:
    """Callers build tables from these. Add to the end; never rename, remove or reorder."""
    assert [f.name for f in fields(pb.MatchRow)] == [
        "phase", "group", "match_id", "side", "round_number", "round_name", "status",
        "participant1_id", "participant2_id", "winner_id", "loser_id", "advancement_type",
        "best_of", "games_won1", "games_won2", "modes_left",
        "next_winner_match_id", "next_loser_match_id", "decided_in",
    ]


def test_picking_matches_by_id() -> None:
    b = pb.generate_single_elim(make_participants(8))
    assert [r.match_id for r in pb.match_rows(b, [7, 2])] == [2, 7]
    assert pb.match_rows(b, []) == []


def test_a_tournament_and_its_changes() -> None:
    t = pb.generate_tournament(make_participants(8), [
        pb.PhaseSpec("pools", "round_robin", groups=2),
        pb.PhaseSpec("cut", "single_elim",
                     entrants=pb.Qualification(pb.top_of_each_group("pools", 2))),
    ])
    key = lambda r: (r.phase, r.group, r.match_id)  # noqa: E731
    table = {key(r): r for r in pb.match_rows(t)}
    assert len(table) == 12
    after = pb.tournament_from_json(pb.tournament_to_json(t))
    after.phases[0].brackets = [pb.play_out(b) for b in after.phases[0].brackets]
    after = pb.advance_phase(after, "cut")
    for (phase, group), ch in pb.tournament_changes(t, after).brackets.items():
        bracket = next(p for p in after.phases if p.id == phase).brackets[group]
        for r in pb.match_rows(
            bracket, ch.matches_added + ch.matches_changed, phase=phase, group=group
        ):
            table[key(r)] = r
    assert table == {key(r): r for r in pb.match_rows(after)}
    with pytest.raises(pb.ValidationError, match="phase= and group="):
        pb.match_rows(after, [1])
