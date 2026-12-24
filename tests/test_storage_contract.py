"""The storage contract: what a caller who keeps brackets in a database relies on.

- Golden payloads (tests/fixtures/v*/) load, pass the invariants, and re-save unchanged.
- A board saves without its history, and numbering carries on when it's loaded back.
- ``bracket_changes`` names exactly the rows an operation moved.
- Errors carry a stable code, a kind and the ids involved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pybracket as pb
import pytest
from pybracket import PhaseSpec, PointsSystem, Qualification, WithdrawalPolicy
from pybracket.errors import PybracketError

from tests.helpers import make_participants, simulate

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = sorted(FIXTURES.glob("v*/*.json"))


def _same(a: Any, b: Any, path: str = "") -> list[str]:
    """Differences between two JSON values, telling 3 from 3.0 (``==`` would not)."""
    if type(a) is not type(b):
        return [f"{path}: {a!r} vs {b!r}"]
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return [f"{path}: keys {sorted(a)} vs {sorted(b)}"]
        return [d for k in a for d in _same(a[k], b[k], f"{path}/{k}")]
    if isinstance(a, list):
        if len(a) != len(b):
            return [f"{path}: length {len(a)} vs {len(b)}"]
        return [d for i, (x, y) in enumerate(zip(a, b, strict=True)) for d in _same(x, y, f"{path}[{i}]")]
    return [] if a == b else [f"{path}: {a!r} vs {b!r}"]


# --------------------------------------------------------------------------------------
# Golden payloads
# --------------------------------------------------------------------------------------


def test_there_is_a_golden_payload_for_the_current_version() -> None:
    names = {p.stem for p in GOLDEN if p.parent.name == f"v{pb.SCHEMA_VERSION}"}
    assert {"single_elim", "double_elim", "round_robin", "swiss", "gauntlet", "league",
            "tournament"} <= names


@pytest.mark.parametrize("path", GOLDEN, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_golden_payload_loads_and_resaves_unchanged(path: Path) -> None:
    """A stored row must load. While its version is current, it must also re-save byte-for-byte.

    If this fails after a change to serialization: an additive key means regenerating the current
    version's payloads (tests/fixtures/make_golden.py). Anything else means bumping
    SCHEMA_VERSION and adding a migration, and the old payloads stay as they are.
    """
    text = path.read_text()
    stored = json.loads(text)
    is_tournament = "phases" in stored
    if is_tournament:
        t = pb.tournament_from_json(text)
        for phase in t.phases:
            for b in phase.brackets:
                pb.check_invariants(b)
        resaved = json.loads(pb.tournament_to_json(t))
    else:
        b = pb.bracket_from_json(text)
        pb.check_invariants(b)
        resaved = json.loads(pb.bracket_to_json(b))
    if stored["schema_version"] == pb.SCHEMA_VERSION:
        assert _same(stored, resaved) == []


@pytest.mark.parametrize(
    "path", [p for p in GOLDEN if "phases" not in json.loads(p.read_text())],
    ids=lambda p: f"{p.parent.name}/{p.stem}",
)
def test_golden_bracket_takes_the_next_operation(path: Path) -> None:
    b = pb.bracket_from_json(path.read_text())
    ready = pb.get_ready_matches(b)
    if not ready:
        pytest.skip("nothing left to play")
    m = ready[0]
    report = pb.report_game if m.best_of > 1 else pb.report_result
    after = report(b, m.id, m.participant1_id)
    pb.check_invariants(after)
    assert after.seq == b.seq + 1


def test_points_and_stats_keep_their_number_types() -> None:
    b = pb.generate_round_robin(make_participants(4), points=PointsSystem(win=3, draw=1, loss=0))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id, stats={"runs": {m.participant1_id: 4},
                                                              "era": {m.participant1_id: 2.5}})
    once = json.loads(pb.bracket_to_json(b))
    twice = json.loads(pb.bracket_to_json(pb.bracket_from_json(json.dumps(once))))
    assert _same(once, twice) == []
    assert once["config"]["points_system"]["win"] == 3
    assert type(once["config"]["points_system"]["win"]) is int


# --------------------------------------------------------------------------------------
# A board without its history
# --------------------------------------------------------------------------------------


def _half_league() -> pb.Bracket:
    b = pb.generate_league(make_participants(6))
    for _ in range(5):
        m = pb.get_ready_matches(b)[0]
        b = pb.report_result(b, m.id, m.participant1_id)
    return b


def test_a_board_saved_without_history_keeps_its_seq() -> None:
    b = _half_league()
    d = pb.bracket_to_dict(b, include_events=False)
    assert "events" not in d and d["seq"] == b.seq == len(b.events)

    loaded = pb.bracket_from_dict(d)
    assert loaded.events == [] and loaded.seq == b.seq
    pb.check_invariants(loaded)

    m = pb.get_ready_matches(loaded)[0]
    after = pb.report_result(loaded, m.id, m.participant1_id)
    assert [e.seq for e in after.events] == [b.seq + 1]  # exactly the one new row to store


def test_the_board_stays_the_same_size_as_the_season_goes_on() -> None:
    b = pb.generate_league(make_participants(8))
    sizes = []
    for _ in range(3):
        sizes.append(len(json.dumps(pb.bracket_to_dict(b, include_events=False))))
        for _ in range(4):
            m = pb.get_ready_matches(b)[0]
            b = pb.report_result(b, m.id, m.participant1_id)
    # Results fill fields that already exist, so the board only grows by those values.
    with_history = len(json.dumps(pb.bracket_to_dict(b)))
    without = len(json.dumps(pb.bracket_to_dict(b, include_events=False)))
    assert without < with_history
    assert max(sizes) - min(sizes) < 1000


def test_history_given_back_separately_is_the_same_bracket() -> None:
    b = _half_league()
    board = pb.bracket_to_dict(b, include_events=False)
    rows = [pb.event_to_dict(e) for e in b.events]
    assert pb.bracket_from_dict(board, events=rows) == b
    assert pb.bracket_from_dict(board, events=list(reversed(rows))) == b  # any row order


def test_history_given_twice_is_refused() -> None:
    d = pb.bracket_to_dict(_half_league())
    with pytest.raises(pb.ValidationError, match="already carries its history"):
        pb.bracket_from_dict(d, events=[])


def test_events_newer_than_the_board_are_refused() -> None:
    b = _half_league()
    board = pb.bracket_to_dict(b, include_events=False)
    board["seq"] = b.seq - 1
    with pytest.raises(pb.ValidationError, match="different versions"):
        pb.bracket_from_dict(board, events=[pb.event_to_dict(e) for e in b.events])


def test_a_payload_from_before_seq_takes_it_from_the_history() -> None:
    b = _half_league()
    d = pb.bracket_to_dict(b)
    del d["seq"]
    assert pb.bracket_from_dict(d).seq == b.seq


def test_reinstate_asks_for_the_history_it_needs() -> None:
    b = _half_league()
    b, _ = pb.withdraw(b, 6, WithdrawalPolicy.EXPUNGE)
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id)
    board = pb.bracket_to_dict(b, include_events=False)

    with pytest.raises(pb.BracketStateError, match="'withdraw' and 'reinstate' events"):
        pb.reinstate(pb.bracket_from_dict(board), 6)

    needed = [pb.event_to_dict(e) for e in b.events if e.op in ("withdraw", "reinstate")]
    back, _ = pb.reinstate(pb.bracket_from_dict(board, events=needed), 6)
    full, _ = pb.reinstate(b, 6)
    assert pb.bracket_to_dict(back, include_events=False) == pb.bracket_to_dict(
        full, include_events=False
    )


def _tournament() -> pb.Tournament:
    t = pb.generate_tournament(
        make_participants(8),
        phases=[
            PhaseSpec("pools", "round_robin", groups=2),
            PhaseSpec(
                "playoffs",
                "single_elim",
                entrants=Qualification(sources=pb.top_of_each_group("pools", 2)),
            ),
        ],
    )
    pools = next(p for p in t.phases if p.id == "pools")
    pools.brackets = [simulate(b) for b in pools.brackets]
    return t


def test_a_tournament_saves_without_any_history() -> None:
    t = _tournament()
    d = pb.tournament_to_dict(t, include_events=False)
    assert "events" not in d
    assert all("events" not in b for p in d["phases"] for b in p["brackets"])

    phase_rows = {
        (p.id, i): [pb.event_to_dict(e) for e in b.events]
        for p in t.phases
        for i, b in enumerate(p.brackets)
    }
    back = pb.tournament_from_dict(
        d, events=[pb.event_to_dict(e) for e in t.events], phase_events=phase_rows
    )
    assert pb.tournament_to_dict(back) == pb.tournament_to_dict(t)

    bare = pb.tournament_from_dict(d)
    after = pb.advance_phase(bare, "playoffs")  # drafts, then publishes: two entries
    assert [e.seq for e in after.events] == [t.seq + 1, t.seq + 2]


# --------------------------------------------------------------------------------------
# bracket_changes
# --------------------------------------------------------------------------------------


def test_a_report_changes_the_match_and_where_its_players_go() -> None:
    b = pb.generate_double_elim(make_participants(8))
    m = pb.get_ready_matches(b)[0]
    after = pb.report_result(b, m.id, m.participant1_id)
    ch = pb.bracket_changes(b, after)
    assert ch.matches_changed[0] == m.id
    assert set(ch.matches_changed) == {m.id, m.next_winner_match_id, m.next_loser_match_id}
    assert ch.matches_added == ch.matches_removed == ()
    assert [e.op for e in ch.events] == ["report_result"]
    assert not ch.rounds_changed and not ch.board_changed


def test_an_unwind_names_the_whole_cascade() -> None:
    b = pb.generate_single_elim(make_participants(8))
    b = simulate(b)
    final = max(b.matches, key=lambda m: m.id)
    first = next(m for m in b.matches if m.id == 1)
    after, signals = pb.unwind_result(b, first.id)
    ch = pb.bracket_changes(b, after)
    assert {s.match_id for s in signals} <= set(ch.matches_changed)
    assert final.id in ch.matches_changed
    assert ch.board_changed  # COMPLETE back to PUBLISHED


def test_a_swiss_round_adds_matches_and_a_round() -> None:
    b = pb.generate_swiss(make_participants(8), rounds=3)
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    after = pb.advance_swiss_round(b)
    ch = pb.bracket_changes(b, after)
    assert len(ch.matches_added) == 4 and ch.rounds_changed


def test_expunging_removes_rows() -> None:
    b = pb.generate_round_robin(make_participants(5))
    after, _ = pb.withdraw(b, 5, WithdrawalPolicy.EXPUNGE)
    ch = pb.bracket_changes(b, after)
    assert ch.participants_removed == (5,)
    assert len(ch.matches_removed) == 5  # four games and the round they would have rested
    assert set(ch.matches_touched) >= set(ch.matches_removed)


def test_no_change_is_falsy() -> None:
    b = pb.generate_single_elim(make_participants(4))
    assert not pb.bracket_changes(b, b)


def test_tournament_changes_name_the_new_phase_brackets() -> None:
    t = _tournament()
    after = pb.advance_phase(t, "playoffs")
    ch = pb.tournament_changes(t, after)
    assert ("playoffs", 0) in ch.brackets
    assert len(ch.brackets[("playoffs", 0)].matches_added) == len(
        next(p for p in after.phases if p.id == "playoffs").brackets[0].matches
    )
    assert "playoffs" in ch.phases_changed
    assert [e.op for e in ch.events] == ["draft_phase", "publish_phase"]


# --------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------


def _error_classes() -> list[type[PybracketError]]:
    return [getattr(pb, n) for n in pb.__all__
            if isinstance(getattr(pb, n), type) and issubclass(getattr(pb, n), PybracketError)]


def test_every_error_has_a_unique_code_and_a_known_kind() -> None:
    classes = _error_classes()
    assert len(classes) >= 9
    codes = [c.code for c in classes]
    assert len(codes) == len(set(codes))
    assert {c.kind for c in classes} <= {"not_found", "conflict", "invalid", "internal"}


def test_a_missing_match_names_itself() -> None:
    b = pb.generate_single_elim(make_participants(4))
    with pytest.raises(pb.MatchNotFoundError) as info:
        pb.report_result(b, 999, 1)
    assert info.value.to_dict() == {
        "code": "match_not_found",
        "kind": "not_found",
        "message": str(info.value),
        "details": {"match_id": 999},
    }


def test_a_state_refusal_is_a_conflict() -> None:
    b = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id)
    with pytest.raises(PybracketError) as info:
        pb.report_result(b, m.id, m.participant1_id)
    assert info.value.kind == "conflict"


def test_validation_errors_are_value_errors() -> None:
    with pytest.raises(ValueError):
        pb.generate_single_elim([])
