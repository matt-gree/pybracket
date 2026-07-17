from __future__ import annotations

import pybracket as pb
import pytest

from tests.helpers import make_participants


def _ops(bracket: pb.Bracket) -> list[str]:
    return [e.op for e in bracket.events]


# --------------------------------------------------------------------------------------
# The trap: transforms regenerate rather than mutate, so they drop the history unless
# every regenerate path carries it forward explicitly. Nothing in the code will remind
# anyone, so it is pinned here.
# --------------------------------------------------------------------------------------


def test_a_league_transform_does_not_drop_the_history() -> None:
    lg = pb.generate_league(make_participants(4))
    assert _ops(lg) == ["generate_league"]

    lg = pb.with_points(lg, pb.PointsSystem(3, 1, 0))

    # with_points calls generate_league internally, which builds a *fresh* bracket with a fresh
    # history. If that is returned as-is, the origin event vanishes and the log starts lying.
    assert _ops(lg) == ["generate_league", "with_points"]


def test_transforms_compose_into_one_continuous_history() -> None:
    lg = pb.generate_league(make_participants(4))
    lg = pb.with_home_away(lg)
    lg = pb.with_points(lg, pb.PointsSystem(3, 1, 0))
    lg = pb.with_best_of(lg, 3)
    assert _ops(lg) == ["generate_league", "with_home_away", "with_points", "with_best_of"]
    assert [e.seq for e in lg.events] == [1, 2, 3, 4]


def test_reseed_does_not_drop_the_history() -> None:
    b = pb.generate_single_elim(make_participants(4))
    b = pb.reseed(b, [4, 3, 2, 1])
    assert _ops(b) == ["generate_single_elim", "reseed"]


def test_with_fixtures_does_not_drop_the_history() -> None:
    lg = pb.generate_league(make_participants(4))
    lg = pb.with_fixtures(lg, [[(1, 2)]], from_matchweek=1)
    assert _ops(lg) == ["generate_league", "with_fixtures"]


# --------------------------------------------------------------------------------------
# The shape
# --------------------------------------------------------------------------------------


def test_generating_a_bracket_is_the_origin_event() -> None:
    b = pb.generate_single_elim(make_participants(4))
    assert len(b.events) == 1
    assert b.events[0].seq == 1
    assert b.events[0].op == "generate_single_elim"


def test_seq_is_monotonic_from_one() -> None:
    b = pb.generate_single_elim(make_participants(4))
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    assert [e.seq for e in b.events] == list(range(1, len(b.events) + 1))


def test_a_reported_result_records_what_it_did() -> None:
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id)

    event = b.events[-1]
    assert event.op == "report_result"
    assert event.target == m.id
    assert event.data["winner_id"] == m.participant1_id


def test_one_event_per_call_not_per_match_touched() -> None:
    """An unwind cascades into downstream matches, but it was one decision by one person."""
    b = pb.generate_single_elim(make_participants(4))
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    final = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, final.id, final.participant1_id)

    semi = next(m for m in b.matches if m.round_number == 1)
    before = len(b.events)
    b, _ = pb.unwind_result(b, semi.id)

    assert len(b.events) == before + 1
    assert b.events[-1].op == "unwind_result"
    # The cascade is in the data, not spread across events.
    assert final.id in b.events[-1].data["cascaded"]


def test_each_game_of_a_series_is_its_own_event() -> None:
    """report_game is one call per game: seven acts, possibly seven different people."""
    b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), 3)
    m = pb.get_ready_matches(b)[0]
    b = pb.report_game(b, m.id, m.participant1_id)
    b = pb.report_game(b, m.id, m.participant1_id)
    assert _ops(b).count("report_game") == 2


# --------------------------------------------------------------------------------------
# Audit — who/when/why, all the caller's
# --------------------------------------------------------------------------------------


def test_the_caller_supplied_audit_rides_along() -> None:
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(
        b,
        m.id,
        m.participant1_id,
        audit=pb.Audit(by="matt", at="2026-07-16T14:03:00", note={"why": "appeal"}),
    )
    audit = b.events[-1].audit
    assert audit.by == "matt"
    assert audit.at == "2026-07-16T14:03:00"
    assert audit.note == {"why": "appeal"}


def test_an_unaudited_call_still_records_the_event() -> None:
    """The audit is optional; the history is not."""
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id)
    assert b.events[-1].audit == pb.Audit()
    assert b.events[-1].audit.by is None


def test_the_library_never_invents_a_timestamp() -> None:
    """No clock: a library that stamps now() cannot record a season that already happened."""
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id)
    assert all(e.audit.at is None for e in b.events)


def test_a_backdated_season_keeps_its_own_dates() -> None:
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id, audit=pb.Audit(at="2019-08-27"))
    assert b.events[-1].audit.at == "2019-08-27"


def test_reporting_is_still_a_pure_function_of_its_inputs() -> None:
    """Two identical calls give identical brackets — which a clock would quietly break."""
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    assert pb.report_result(b, m.id, m.participant1_id) == pb.report_result(
        b, m.id, m.participant1_id
    )


# --------------------------------------------------------------------------------------
# Serialization
# --------------------------------------------------------------------------------------


def test_history_survives_a_round_trip() -> None:
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id, audit=pb.Audit(by="matt", at=1563000000))

    assert pb.bracket_from_dict(pb.bracket_to_dict(b)) == b
    assert pb.bracket_from_json(pb.bracket_to_json(b)) == b


def test_a_payload_without_events_loads_as_an_empty_history() -> None:
    """Additive key: a payload written before the log existed is not wrong, just silent."""
    b = pb.generate_single_elim(make_participants(4))
    data = pb.bracket_to_dict(b)
    del data["events"]
    assert pb.bracket_from_dict(data).events == []


@pytest.mark.parametrize("at", ["2026-07-16T14:03:00", 1563000000, 1563000000.5, None])
def test_every_allowed_timestamp_survives_json(at: str | int | float | None) -> None:
    """`at` is typed to the scalars JSON keeps, so serialization cannot fail on it."""
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id, audit=pb.Audit(at=at))
    assert pb.bracket_from_json(pb.bracket_to_json(b)).events[-1].audit.at == at
