"""Manual pairings and awarded byes: the TO drives a Swiss round.

`advance_swiss_round(pairings=)` is the pairing escape hatch — compute pairings however
you like (club avoidance, an external FIDE engine) and hand them in as data. `byes=`
awards named players a credited bye instead of a pairing: WIN (full point), DRAW (the
chess half-point bye), ZERO (recorded absence). `add_participant(bye_credit=)` awards the
same credit for the rounds a late entrant missed. All of it lives on real bye matches, so
standings keep re-deriving from the board.
"""
from __future__ import annotations

import pybracket as pb
import pytest
from pybracket import ByeCredit, MatchStatus, Participant, PointsSystem

from tests.helpers import make_participants


def _play_round(b: pb.Bracket) -> pb.Bracket:
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    return b


def _round_pairs(b: pb.Bracket, n: int) -> set[frozenset[int]]:
    return {
        frozenset((m.participant1_id, m.participant2_id))
        for m in b.matches
        if m.round_number == n and m.participant2_id is not None
    }


def _chess_swiss(n: int = 8, rounds: int = 3) -> pb.Bracket:
    return pb.generate_swiss(
        make_participants(n), rounds=rounds, points=PointsSystem(win=1, draw=0.5, loss=0)
    )


# ---------------------------------------------------------------- manual pairings


def test_manual_pairings_build_the_round_exactly_as_given() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    wanted = [(1, 6), (2, 7), (3, 8), (4, 5)]
    b = pb.advance_swiss_round(b, pairings=wanted)
    assert _round_pairs(b, 2) == {frozenset(p) for p in wanted}
    ev = b.events[-1]
    assert ev.op == "advance_swiss_round"
    assert ev.data["manual"] is True


def test_external_engine_pattern() -> None:
    """The custom-logic path: a caller-supplied function computes the round, the library
    plays it. No registry, no callables in config — the function's *output* is handed in."""

    def my_pairing_fn(bracket: pb.Bracket) -> list[tuple[int, int]]:
        standings = [s.participant_id for s in pb.get_standings(bracket)]
        return [(standings[i], standings[i + 1]) for i in range(0, len(standings), 2)]

    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    b = pb.advance_swiss_round(b, pairings=my_pairing_fn(b))
    assert len(_round_pairs(b, 2)) == 4


def test_manual_round_plays_out_and_the_algorithm_resumes_after() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    b = pb.advance_swiss_round(b, pairings=[(1, 6), (2, 7), (3, 8), (4, 5)])
    b = _play_round(b)
    b = pb.advance_swiss_round(b)  # round 3: back to the algorithm
    assert len(_round_pairs(b, 3)) == 4


def test_manual_coverage_is_exact() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    with pytest.raises(pb.ValidationError, match="not in the round"):
        pb.advance_swiss_round(b, pairings=[(1, 6), (2, 7), (3, 8)])  # 4 and 5 missing
    with pytest.raises(pb.ValidationError, match="more than once"):
        pb.advance_swiss_round(b, pairings=[(1, 6), (1, 7), (3, 8), (4, 5)])
    with pytest.raises(pb.ValidationError, match="themselves"):
        pb.advance_swiss_round(b, pairings=[(1, 1), (2, 7), (3, 8), (4, 5)])
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.advance_swiss_round(b, pairings=[(1, 99), (2, 7), (3, 8), (4, 5)])


def test_manual_refuses_withdrawn_players() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    b, _ = pb.withdraw(b, 8, pb.WithdrawalPolicy.VOID_REMAINING)
    with pytest.raises(pb.ValidationError, match="withdrawn"):
        pb.advance_swiss_round(b, pairings=[(1, 6), (2, 7), (3, 8)], byes={4: ByeCredit.WIN, 5: ByeCredit.WIN})


def test_rematches_refused_unless_allowed() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    r1 = [tuple(sorted(p)) for p in _round_pairs(b, 1)]
    with pytest.raises(pb.ValidationError, match="allow_repeats"):
        pb.advance_swiss_round(b, pairings=r1)
    b = pb.advance_swiss_round(b, pairings=r1, allow_repeats=True)
    assert _round_pairs(b, 2) == _round_pairs(b, 1)


def test_manual_odd_field_needs_a_bye() -> None:
    b = _play_round(pb.generate_swiss(make_participants(5), rounds=3))
    with pytest.raises(pb.ValidationError, match="byes="):
        pb.advance_swiss_round(b, pairings=[(1, 4), (2, 3)])


# ---------------------------------------------------------------- awarded byes


def test_requested_half_point_bye() -> None:
    """The chess flow: player 3 requests round 2 off; everyone else pairs normally."""
    b = _play_round(_chess_swiss())
    b = pb.advance_swiss_round(b, byes={3: ByeCredit.DRAW})
    bye_match = next(
        m for m in b.matches if m.round_number == 2 and m.participant1_id == 3
    )
    assert bye_match.status is MatchStatus.BYE
    assert bye_match.bye_credit is ByeCredit.DRAW
    assert len(_round_pairs(b, 2)) == 3  # 8 minus the sit-out, 7 -> 3 pairs + algo bye
    standing = next(s for s in pb.get_standings(b) if s.participant_id == 3)
    assert standing.draws == 1
    assert standing.points == pytest.approx(1.5)  # a round-1 win plus the half point


def test_zero_credit_bye_records_the_absence_without_scoring() -> None:
    b = _play_round(_chess_swiss())
    b = pb.advance_swiss_round(b, byes={5: ByeCredit.ZERO})
    standing = next(s for s in pb.get_standings(b) if s.participant_id == 5)
    assert (standing.wins, standing.draws) == (0, 0)
    assert standing.advancement_type_counts.get(pb.AdvancementType.BYE) == 1


def test_string_credits_are_coerced() -> None:
    b = _play_round(_chess_swiss())
    b = pb.advance_swiss_round(b, byes={3: "draw"})
    assert b.events[-1].data["byes"] == [[3, "draw"]]


def test_full_point_repeat_bye_is_guarded() -> None:
    b = _play_round(pb.generate_swiss(make_participants(5), rounds=4))
    bye_pid = next(m.winner_id for m in b.matches if m.status is MatchStatus.BYE)
    with pytest.raises(pb.ValidationError, match="allow_repeats"):
        pb.advance_swiss_round(b, byes={bye_pid: ByeCredit.WIN})
    # A requested half-point repeat is the player's business, not a fairness problem.
    b = pb.advance_swiss_round(b, byes={bye_pid: ByeCredit.DRAW})
    assert len(_round_pairs(b, 2)) == 2


def test_awarded_bye_blocks_the_algorithmic_bye_later() -> None:
    """Per FIDE, a player holding any bye is passed over for the pairing-allocated bye."""
    b = _play_round(_chess_swiss(n=7))
    r1_bye = next(m.winner_id for m in b.matches if m.round_number == 1 and m.status is MatchStatus.BYE)
    b = pb.advance_swiss_round(b, byes={5: ByeCredit.DRAW})
    b = _play_round(b)
    b = pb.advance_swiss_round(b)
    r3_bye = next(
        m.winner_id
        for m in b.matches
        if m.round_number == 3 and m.status is MatchStatus.BYE
    )
    assert r3_bye not in (r1_bye, 5)


def test_awarded_byes_refuse_unknown_and_withdrawn() -> None:
    b = _play_round(_chess_swiss())
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.advance_swiss_round(b, byes={99: ByeCredit.DRAW})
    b, _ = pb.withdraw(b, 4, pb.WithdrawalPolicy.VOID_REMAINING)
    with pytest.raises(pb.ValidationError, match="withdrawn"):
        pb.advance_swiss_round(b, byes={4: ByeCredit.DRAW})


def test_bye_credit_survives_serialization() -> None:
    b = _play_round(_chess_swiss())
    b = pb.advance_swiss_round(b, byes={3: ByeCredit.DRAW})
    rt = pb.bracket_from_json(pb.bracket_to_json(b))
    bye_match = next(m for m in rt.matches if m.round_number == 2 and m.participant1_id == 3)
    assert bye_match.bye_credit is ByeCredit.DRAW
    assert [s.points for s in pb.get_standings(rt)] == [s.points for s in pb.get_standings(b)]


# ---------------------------------------------------------------- late entry credit


def test_late_entrant_with_half_point_credit_per_missed_round() -> None:
    b = _play_round(_chess_swiss(rounds=4))
    b = _play_round(pb.advance_swiss_round(b))
    b = pb.add_participant(
        b, Participant(id=99, name="Late Larry", seed=9), bye_credit=ByeCredit.DRAW
    )
    standing = next(s for s in pb.get_standings(b) if s.participant_id == 99)
    assert standing.draws == 2  # one awarded bye per missed round
    assert standing.points == pytest.approx(1.0)
    ev = b.events[-1]
    assert ev.data["bye_credit"] == "draw"
    assert ev.data["credited_rounds"] == [1, 2]
    # The credit is on the board, one bye match per missed round, inside those rounds.
    for n in (1, 2):
        rnd = next(r for r in b.rounds if r.number == n)
        m = next(
            x for x in b.matches if x.round_number == n and x.participant1_id == 99
        )
        assert m.id in rnd.match_ids
        assert m.status is MatchStatus.BYE
        assert m.bye_credit is ByeCredit.DRAW


def test_late_entrant_default_still_scores_nothing() -> None:
    b = _play_round(_chess_swiss())
    b = pb.add_participant(b, Participant(id=99, name="Late Larry", seed=9))
    standing = next(s for s in pb.get_standings(b) if s.participant_id == 99)
    assert (standing.wins, standing.draws, standing.points) == (0, 0, 0.0)
    assert not any(m.participant1_id == 99 for m in b.matches)
