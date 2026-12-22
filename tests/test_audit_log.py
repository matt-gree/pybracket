from __future__ import annotations

import pybracket as pb
import pytest

from tests.helpers import lower_seed_wins, make_participants, simulate


def _ops(subject: pb.Bracket | pb.Tournament) -> list[str]:
    return [e.op for e in subject.events]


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


def test_with_participants_does_not_drop_the_history() -> None:
    b = pb.generate_single_elim(make_participants(4))
    b = pb.with_participants(b, make_participants(5))
    assert _ops(b) == ["generate_single_elim", "with_participants"]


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


# --------------------------------------------------------------------------------------
# Multi-stage: the tournament keeps its own log for phase-level acts
# --------------------------------------------------------------------------------------


def _pools_cut(cut_format: str = "single_elim") -> pb.Tournament:
    return pb.generate_tournament(
        make_participants(8),
        phases=[
            pb.PhaseSpec("pools", "round_robin", groups=2),
            pb.PhaseSpec(
                "cut",
                cut_format,
                entrants=pb.Qualification(sources=pb.top_of_each_group("pools", 2)),
            ),
        ],
    )


def _play(t: pb.Tournament, phase_id: str) -> None:
    phase = next(p for p in t.phases if p.id == phase_id)
    for i, bracket in enumerate(phase.brackets):
        phase.brackets[i] = simulate(bracket, advance_swiss=phase.format == "swiss")


def test_generating_a_tournament_is_the_origin_event() -> None:
    t = _pools_cut()
    assert _ops(t) == ["generate_tournament"]
    assert t.events[0].seq == 1


@pytest.mark.parametrize("cut_format", ["single_elim", "double_elim", "round_robin"])
def test_a_phase_bracket_records_the_build_not_a_generate(cut_format: str) -> None:
    """The open question, settled: nobody called generate_*, so the log must not claim they did.

    Elim phases are built via build_single_elim/build_double_elim, which bypass the generate_*
    wrappers that record the origin; round-robin phases go through generate_round_robin, which
    records one. That asymmetry was an artifact of the call path, not a real difference — the
    phase build is the *tournament's* act either way, so every phase bracket records it the same.
    """
    t = _pools_cut(cut_format)
    _play(t, "pools")
    t = pb.advance_phase(t, "cut")

    cut = t.phases[1].brackets[0]
    assert _ops(cut) == ["phase_build"]
    assert cut.events[0].target == "cut"
    assert not any(op.startswith("generate_") for op in _ops(cut))


def test_the_field_phase_is_built_too() -> None:
    """Phase 0 is not drafted, but it is still built by the tournament rather than a caller."""
    t = _pools_cut()
    for i, bracket in enumerate(t.phases[0].brackets):
        assert _ops(bracket) == ["phase_build"]
        assert bracket.events[0].target == "pools"
        assert bracket.events[0].data["group"] == i


def test_a_new_phase_starts_with_a_fresh_bracket_history() -> None:
    """The cut is a new bracket; the pools' history belongs to the pools."""
    t = _pools_cut()
    _play(t, "pools")
    t = pb.advance_phase(t, "cut")

    assert len(_ops(t.phases[0].brackets[0])) > 1  # the pool was played
    assert _ops(t.phases[1].brackets[0]) == ["phase_build"]


def test_drafting_and_publishing_record_on_the_tournament() -> None:
    t = _pools_cut()
    _play(t, "pools")
    t = pb.draft_phase(t, "cut", audit=pb.Audit(by="matt"))
    t = pb.publish_phase(t, "cut")

    assert _ops(t) == ["generate_tournament", "draft_phase", "publish_phase"]
    assert t.events[1].target == "cut"
    assert t.events[1].audit.by == "matt"


def test_a_manual_reseed_is_visible_in_the_draft_event() -> None:
    t = _pools_cut()
    _play(t, "pools")
    order = [p.id for p in pb.draft_phase(t, "cut").phases[1].brackets[0].participants]
    t = pb.draft_phase(t, "cut", new_seed_order=list(reversed(order)))

    assert t.events[-1].data["manual"] is True
    assert t.events[-1].data["seed_order"] == list(reversed(order))


def test_advance_phase_records_the_two_acts_it_performs() -> None:
    """advance_phase is sugar for draft+publish, so both routes leave the same history.

    Recording a single "advance_phase" event instead would make two tournaments with identical
    boards unequal purely because of which convenience function got called.
    """
    t = _pools_cut()
    _play(t, "pools")

    stepwise = pb.publish_phase(pb.draft_phase(t, "cut"), "cut")
    combined = pb.advance_phase(t, "cut")

    assert _ops(combined) == ["generate_tournament", "draft_phase", "publish_phase"]
    assert stepwise == combined


def test_preview_and_revert_record() -> None:
    t = _pools_cut()
    t = pb.preview_phase(t, "cut")
    t = pb.revert_phase(t, "cut")
    assert _ops(t) == ["generate_tournament", "preview_phase", "revert_phase"]


def test_editing_a_phase_result_records_on_both_logs() -> None:
    """Two logs, two granularities: the tournament records the decision, the bracket the work."""
    t = _pools_cut()
    _play(t, "pools")

    pool = t.phases[0].brackets[0]
    m = pool.matches[0]
    loser = (
        m.participant2_id if m.winner_id == m.participant1_id else m.participant1_id
    )
    t = pb.edit_phase_result(t, "pools", m.id, loser, audit=pb.Audit(by="matt"))

    assert _ops(t)[-1] == "edit_phase_result"
    assert t.events[-1].target == "pools"
    assert t.events[-1].data["match_id"] == m.id
    assert _ops(t.phases[0].brackets[0])[-2:] == ["unwind_result", "report_result"]


def test_unwinding_a_phase_result_records() -> None:
    t = _pools_cut()
    _play(t, "pools")
    m = t.phases[0].brackets[0].matches[0]
    t, _ = pb.unwind_phase_result(t, "pools", m.id)

    assert _ops(t)[-1] == "unwind_phase_result"
    assert t.events[-1].data["match_id"] == m.id


def test_a_tournament_never_invents_a_timestamp() -> None:
    t = _pools_cut()
    _play(t, "pools")
    t = pb.advance_phase(t, "cut")
    assert all(e.audit.at is None for e in t.events)


def test_tournament_history_survives_a_round_trip() -> None:
    t = _pools_cut()
    _play(t, "pools")
    t = pb.advance_phase(t, "cut", audit=pb.Audit(by="matt", at=1563000000))

    assert pb.tournament_from_dict(pb.tournament_to_dict(t)) == t
    assert pb.tournament_from_json(pb.tournament_to_json(t)) == t


def test_a_tournament_payload_without_events_loads_as_an_empty_history() -> None:
    t = _pools_cut()
    data = pb.tournament_to_dict(t)
    del data["events"]
    assert pb.tournament_from_dict(data).events == []


# --------------------------------------------------------------------------------------
# Swiss: the repair policy is the part worth recording
# --------------------------------------------------------------------------------------


def _swiss_paired_past(n: int = 8, rounds: int = 3, through: int = 1) -> pb.Bracket:
    """An n-player Swiss played to chalk for `through` rounds, with the next round paired."""
    b = pb.generate_swiss(make_participants(n), rounds=rounds)
    for _ in range(through):
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, lower_seed_wins(b, m))
        if max(x.round_number for x in b.matches) < rounds:
            b = pb.advance_swiss_round(b)
    return b


def _round1_match(b: pb.Bracket) -> pb.Match:
    return next(m for m in b.matches if m.round_number == 1 and m.winner_id is not None)


def test_pairing_the_next_swiss_round_records() -> None:
    b = pb.generate_swiss(make_participants(8), rounds=3)
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, lower_seed_wins(b, m))
    b = pb.advance_swiss_round(b, audit=pb.Audit(by="matt"))

    assert _ops(b)[-1] == "advance_swiss_round"
    assert b.events[-1].data["round_number"] == 2
    assert b.events[-1].audit.by == "matt"


def test_a_swiss_edit_records_the_policy_that_repaired_the_rounds() -> None:
    """The policy is the whole point: it is what a TO would have to explain afterwards.

    Before this, edit_swiss_result left a bare "report_result" — the correction was visible but
    the REGENERATE that threw away two paired rounds was not.
    """
    b = _swiss_paired_past()
    m = _round1_match(b)
    loser = m.participant2_id if m.winner_id == m.participant1_id else m.participant1_id
    b, _ = pb.edit_swiss_result(
        b, m.id, loser, pb.SwissEditPolicy.REGENERATE, audit=pb.Audit(by="matt")
    )

    assert _ops(b)[-1] == "edit_swiss_result"
    assert b.events[-1].target == m.id
    assert b.events[-1].data["policy"] == "regenerate"
    assert b.events[-1].data["new_winner_id"] == loser
    assert b.events[-1].audit.by == "matt"


def test_a_swiss_edit_is_one_event_however_much_it_repairs() -> None:
    """The same trap as the unwind cascade, one layer down.

    REGENERATE drops the stale rounds and re-pairs by looping advance_swiss_round, which is itself
    a recording public op; the corrected result goes back on via report_result, another one. Both
    are *consequences* of the single decision the caller made, so neither may appear as an act
    they performed — the policy event is the whole record.
    """
    b = _swiss_paired_past(rounds=4, through=3)
    m = _round1_match(b)
    loser = m.participant2_id if m.winner_id == m.participant1_id else m.participant1_id
    before = len(b.events)
    advances = _ops(b).count("advance_swiss_round")

    b, _ = pb.edit_swiss_result(b, m.id, loser, pb.SwissEditPolicy.REGENERATE)

    # Rounds 3-4 are dropped and round 2 re-paired; the repair stops at the first round it cannot
    # pair from a complete frontier, which is why the tail waits for round 2 to be played.
    assert max(x.round_number for x in b.matches) == 2
    assert _ops(b)[before:] == ["edit_swiss_result"]
    assert _ops(b).count("advance_swiss_round") == advances


def test_unwinding_a_swiss_result_records_the_policy() -> None:
    b = _swiss_paired_past()
    m = _round1_match(b)
    b, _ = pb.unwind_swiss_result(b, m.id, pb.SwissEditPolicy.KEEP)

    assert _ops(b)[-1] == "unwind_swiss_result"
    assert b.events[-1].data["policy"] == "keep"


def test_unwinding_a_swiss_game_records_the_policy() -> None:
    b = pb.set_best_of(pb.generate_swiss(make_participants(8), rounds=3), 3)
    for m in pb.get_ready_matches(b):
        w = lower_seed_wins(b, m)
        b = pb.report_game(b, m.id, w)
        b = pb.report_game(b, m.id, w)
    b = pb.advance_swiss_round(b)

    m = _round1_match(b)
    b, _ = pb.unwind_swiss_game(b, m.id, pb.SwissEditPolicy.KEEP)
    assert _ops(b)[-1] == "unwind_swiss_game"


def test_previewing_a_swiss_edit_records_nothing() -> None:
    """swiss_edit_impact probes each policy on throwaway copies; a preview is not an act."""
    b = _swiss_paired_past()
    m = _round1_match(b)
    loser = m.participant2_id if m.winner_id == m.participant1_id else m.participant1_id
    before = list(b.events)
    pb.swiss_edit_impact(b, m.id, loser)
    assert b.events == before


@pytest.mark.parametrize("op", ["edit", "unwind"])
def test_a_swiss_phase_correction_names_who_made_it_in_the_brackets_own_log(op: str) -> None:
    # Every other format passed the audit down; the Swiss path dropped it.
    t = pb.generate_tournament(
        make_participants(8), phases=[pb.PhaseSpec("swiss", "swiss", config={"rounds": 2})]
    )
    b = t.phases[0].brackets[0]
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    t.phases[0].brackets[0] = pb.advance_swiss_round(b)
    match = t.phases[0].brackets[0].matches[0]
    who = pb.Audit(by="matt", at="2026-12-22")
    keep = pb.SwissEditPolicy.KEEP
    if op == "edit":
        t = pb.edit_phase_result(
            t, "swiss", match.id, match.participant2_id, swiss_policy=keep, audit=who
        )
    else:
        t, _ = pb.unwind_phase_result(t, "swiss", match.id, swiss_policy=keep, audit=who)
    assert t.phases[0].brackets[0].events[-1].audit == who
