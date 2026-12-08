"""tournament_placements: one final standing for a whole multi-stage event."""

from __future__ import annotations

import pybracket as pb
import pytest
from pybracket import PhaseSpec, Qualification, Tournament

from tests.helpers import make_participants, simulate


def _play(t: Tournament, phase_id: str) -> None:
    phase = next(p for p in t.phases if p.id == phase_id)
    for i, b in enumerate(phase.brackets):
        phase.brackets[i] = simulate(b, advance_swiss=phase.format == "swiss")


def _pools_then_bracket(players: int = 16, pools: int = 4, cut: int = 2) -> Tournament:
    t = pb.generate_tournament(
        make_participants(players),
        phases=[
            PhaseSpec("pools", "round_robin", groups=pools),
            PhaseSpec(
                "playoffs",
                "single_elim",
                entrants=Qualification(sources=pb.top_of_each_group("pools", cut)),
            ),
        ],
    )
    _play(t, "pools")
    t = pb.advance_phase(t, "playoffs")
    _play(t, "playoffs")
    return t


def test_everyone_placed_once_playoff_entrants_first() -> None:
    t = _pools_then_bracket()
    final = pb.tournament_placements(t)
    assert sorted(p.participant_id for p in final) == list(range(1, 17))
    assert [p.position for p in final] == list(range(1, 17))
    playoff_ids = {p.id for p in t.phases[1].brackets[0].participants}
    assert {p.participant_id for p in final[:8]} == playoff_ids


def test_the_playoff_order_is_the_playoffs_own() -> None:
    t = _pools_then_bracket()
    own = pb.get_placements(t.phases[1].brackets[0])
    final = pb.tournament_placements(t)
    assert [p.participant_id for p in final[:2]] == [p.participant_id for p in own[:2]]
    assert final[0].position_label == "1st"
    assert final[0].eliminated_in == ""
    assert final[1].eliminated_in.startswith("playoffs: ")


def test_pool_finishers_share_a_tier_by_their_place_in_the_pool() -> None:
    t = _pools_then_bracket()
    final = pb.tournament_placements(t)
    third_in_pool = {r.participant_id for r in pb.phase_results(t, "pools") if r.rank == 3}
    assert {p.participant_id for p in final[8:12]} == third_in_pool
    assert {p.position_label for p in final[8:12]} == {"Top 12"}
    assert {p.eliminated_in for p in final[8:12]} == {"pools"}
    assert {p.position_label for p in final[12:16]} == {"Top 16"}


def test_league_season_then_playoffs() -> None:
    t = pb.generate_tournament(
        make_participants(8),
        phases=[
            PhaseSpec("season", "league"),
            PhaseSpec("playoffs", "single_elim",
                      entrants=Qualification(sources=pb.top("season", 4))),
        ],
    )
    _play(t, "season")
    t = pb.advance_phase(t, "playoffs")
    _play(t, "playoffs")
    final = pb.tournament_placements(t)
    season = [s.participant_id for s in pb.get_standings(t.phases[0].brackets[0])]
    assert [p.participant_id for p in final[4:]] == season[4:]
    assert [p.position_label for p in final[4:]] == ["5th", "6th", "7th", "8th"]


def test_divisions_rank_like_pools() -> None:
    t = pb.generate_tournament(
        make_participants(8),
        phases=[
            PhaseSpec("season", "league", groups=2),
            PhaseSpec("final", "single_elim",
                      entrants=Qualification(sources=pb.top_of_each_group("season", 1))),
        ],
    )
    _play(t, "season")
    t = pb.advance_phase(t, "final")
    _play(t, "final")
    final = pb.tournament_placements(t)
    assert [p.position_label for p in final[2:4]] == ["Top 4", "Top 4"]
    assert len(final) == 8


def test_gold_and_silver_rank_in_declared_order_unless_told() -> None:
    def build(first: str, second: str) -> Tournament:
        specs = {
            "gold": PhaseSpec("gold", "single_elim",
                              entrants=Qualification(sources=pb.top_of_each_group("pools", 2))),
            "silver": PhaseSpec("silver", "single_elim", entrants=Qualification(
                sources=pb.places("pools", 3, 4))),
        }
        t = pb.generate_tournament(
            make_participants(8),
            phases=[PhaseSpec("pools", "round_robin", groups=2), specs[first], specs[second]],
        )
        _play(t, "pools")
        for pid in (first, second):
            t = pb.advance_phase(t, pid)
            _play(t, pid)
        return t

    t = build("gold", "silver")
    gold = {p.id for p in t.phases[1].brackets[0].participants}
    assert {p.participant_id for p in pb.tournament_placements(t)[:4]} == gold

    t = build("silver", "gold")
    gold = {p.id for p in t.phases[2].brackets[0].participants}
    final = pb.tournament_placements(t, phase_order=["gold", "silver", "pools"])
    assert {p.participant_id for p in final[:4]} == gold
    with pytest.raises(pb.ValidationError, match="every phase"):
        pb.tournament_placements(t, phase_order=["gold"])


def test_refused_until_every_phase_is_done() -> None:
    t = pb.generate_tournament(
        make_participants(8),
        phases=[
            PhaseSpec("pools", "round_robin", groups=2),
            PhaseSpec("playoffs", "single_elim",
                      entrants=Qualification(sources=pb.top_of_each_group("pools", 2))),
        ],
    )
    with pytest.raises(pb.BracketStateError, match="not complete"):
        pb.tournament_placements(t)


def test_a_single_phase_matches_its_own_placements() -> None:
    t = pb.generate_tournament(make_participants(8), phases=[PhaseSpec("main", "double_elim")])
    _play(t, "main")
    own = pb.get_placements(t.phases[0].brackets[0])
    final = pb.tournament_placements(t)
    assert [(p.participant_id, p.position_label) for p in final] == [
        (p.participant_id, p.position_label) for p in own
    ]
