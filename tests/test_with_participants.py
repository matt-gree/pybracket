"""with_participants: reshape the field while signups are open, without losing history."""
from __future__ import annotations

from collections.abc import Callable

import pybracket as pb
import pytest

from tests.helpers import make_participants


def test_add_entrant_regenerates_the_bracket() -> None:
    b = pb.generate_single_elim(make_participants(4))
    b5 = pb.with_participants(b, make_participants(5))
    assert len(b5.participants) == 5
    assert [e.op for e in b5.events] == ["generate_single_elim", "with_participants"]
    assert b5.events[-1].data == {"added": [5], "removed": []}


def test_drop_entrant_updates_division_rosters() -> None:
    lg = pb.generate_league(make_participants(6), divisions=2)
    lg2 = pb.with_participants(lg, [p for p in lg.participants if p.id != 3])
    assert lg2.events[-1].data == {"added": [], "removed": [3]}
    # Snake over the surviving seeds (1,2,4,5,6) — the dropped id appears nowhere.
    assert lg2.config["divisions"] == [[1, 5, 6], [2, 4]]
    assert all(3 not in (m.participant1_id, m.participant2_id) for m in lg2.matches)


def test_draft_state_survives_the_regenerate() -> None:
    lg = pb.generate_league(make_participants(4), state=pb.BracketState.DRAFT)
    grown = pb.with_participants(lg, make_participants(6))
    assert grown.state is pb.BracketState.DRAFT
    # ... and the grown bracket publishes and plays normally.
    published = pb.publish_bracket(grown)
    m = pb.get_ready_matches(published)[0]
    assert pb.report_result(published, m.id, m.participant1_id)


def test_refused_once_a_result_is_in() -> None:
    lg = pb.generate_league(make_participants(4))
    m = pb.get_ready_matches(lg)[0]
    lg = pb.report_result(lg, m.id, m.participant1_id)
    with pytest.raises(pb.BracketStateError):
        pb.with_participants(lg, make_participants(5))


def test_manual_fixtures_league_refused_with_pointer() -> None:
    lg = pb.generate_league(make_participants(4), fixtures=[[(1, 2), (3, 4)]])
    with pytest.raises(pb.ValidationError, match=r"generate_league\(\.\.\., fixtures=\.\.\.\)"):
        pb.with_participants(lg, make_participants(5))


def test_survivors_truncation_survives_the_regenerate() -> None:
    q = pb.generate_single_elim(make_participants(8), survivors=4)
    q2 = pb.with_participants(q, make_participants(16))
    assert q2.config["truncated_to"] == 4


def test_points_system_survives_the_regenerate() -> None:
    """The rebuild-from-config trap, config edition: regenerating swiss/round robin used to
    drop points_system (and round robin its pool_index) because nobody passed them back to
    the generator. League always preserved both; these must too.
    """
    ps = pb.PointsSystem(win=2, draw=1, loss=0)
    sw = pb.generate_swiss(make_participants(4), rounds=3, points=ps)
    sw2 = pb.with_participants(sw, make_participants(6))
    assert sw2.config.get("points_system") == ps

    rr = pb.generate_round_robin(make_participants(4), points=ps, pool_index=2)
    rr2 = pb.with_participants(rr, make_participants(5))
    assert rr2.config.get("points_system") == ps
    assert rr2.config.get("pool_index") == 2


def test_duplicate_ids_are_refused() -> None:
    b = pb.generate_round_robin(make_participants(4))
    doubled = make_participants(4) + [pb.Participant(id=4, seed=5, name="Again")]
    with pytest.raises(pb.ValidationError):
        pb.with_participants(b, doubled)


def test_callers_list_is_not_aliased_into_the_bracket() -> None:
    field = make_participants(5)
    b = pb.with_participants(pb.generate_round_robin(make_participants(4)), field)
    field[0].name = "Mutated after the call"
    assert all(p.name != "Mutated after the call" for p in b.participants)


def test_event_survives_a_save() -> None:
    b = pb.with_participants(pb.generate_swiss(make_participants(4), rounds=3),
                             make_participants(6))
    again = pb.bracket_from_json(pb.bracket_to_json(b))
    assert [e.op for e in again.events] == ["generate_swiss", "with_participants"]
    assert again.events[-1].data["added"] == [5, 6]


def test_composes_with_the_other_transforms_one_event_each() -> None:
    lg = pb.generate_league(make_participants(4), state=pb.BracketState.DRAFT)
    lg = pb.with_participants(lg, make_participants(6))
    lg = pb.reseed(lg, [6, 5, 4, 3, 2, 1])
    lg = pb.with_points(lg, pb.PointsSystem(3, 1, 0))
    assert [e.op for e in lg.events] == [
        "generate_league", "with_participants", "reseed", "with_points",
    ]
    assert [e.seq for e in lg.events] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "build",
    [
        lambda: pb.generate_single_elim(make_participants(4)),
        lambda: pb.generate_double_elim(make_participants(4)),
        lambda: pb.generate_round_robin(make_participants(4)),
        lambda: pb.generate_swiss(make_participants(4), rounds=3),
        lambda: pb.generate_gauntlet(make_participants(4), style="single"),
        lambda: pb.generate_league(make_participants(4), divisions=2),
    ],
)
def test_every_format_regrows_and_completes(build: Callable[[], pb.Bracket]) -> None:
    b = pb.with_participants(build(), make_participants(6))
    assert len(b.participants) == 6
    guard = 0
    while not pb.is_complete(b):
        guard += 1
        assert guard < 40
        ready = pb.get_ready_matches(b)
        if not ready:
            b = pb.advance_swiss_round(b)
            continue
        for m in ready:
            b = pb.report_result(b, m.id, pb.get_match(b, m.id).participant1_id)
