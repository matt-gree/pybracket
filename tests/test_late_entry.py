"""add_participant: FIDE-style late entry into a started Swiss event.

The lazy pairing makes this cheap: the entrant joins the field, the next
advance_swiss_round pairs them, and the rounds they missed score zero (the FIDE default
for late entries) — no ranking code learns anything new.
"""
from __future__ import annotations

import pybracket as pb
import pytest
from pybracket import MatchStatus, Participant, WithdrawalPolicy

from tests.helpers import make_participants


def _late(seed: int = 99) -> Participant:
    return Participant(id=99, name="Late Larry", seed=seed)


def _play_round(b: pb.Bracket) -> pb.Bracket:
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    return b


def test_late_entrant_is_paired_into_the_next_round() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    b = pb.add_participant(b, _late())
    b = pb.advance_swiss_round(b)
    round2 = [m for m in b.matches if m.round_number == 2]
    on_board = {m.participant1_id for m in round2} | {m.participant2_id for m in round2}
    assert 99 in on_board
    # 9 actives -> four pairs and a bye somewhere.
    assert sum(1 for m in round2 if m.status is MatchStatus.BYE) == 1


def test_missed_rounds_score_zero() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    b = pb.add_participant(b, _late())
    standing = next(s for s in pb.get_standings(b) if s.participant_id == 99)
    assert (standing.wins, standing.draws, standing.losses) == (0, 0, 0)
    assert standing.points == 0.0


def test_late_entrant_enters_the_bottom_score_group() -> None:
    """After round 1 the entrant is a 0-pointer: their round-2 opponent must come from the
    0-win group (8 players -> 4 losers; with the entrant that group has odd size 5, so one
    member byes or floats — but the entrant can never be paired against a 1-0 player while
    0-pointers remain unpaired)."""
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    losers = {m.loser_id for m in b.matches if m.status is MatchStatus.COMPLETED}
    b = pb.add_participant(b, _late())
    b = pb.advance_swiss_round(b)
    entrant_match = next(
        m
        for m in b.matches
        if m.round_number == 2 and 99 in (m.participant1_id, m.participant2_id)
    )
    if entrant_match.status is not MatchStatus.BYE:
        opponent = (
            entrant_match.participant2_id
            if entrant_match.participant1_id == 99
            else entrant_match.participant1_id
        )
        assert opponent in losers


def test_refused_for_elimination_formats() -> None:
    for b in (
        pb.generate_single_elim(make_participants(4)),
        pb.generate_double_elim(make_participants(4)),
        pb.generate_gauntlet(make_participants(4), "single"),
    ):
        with pytest.raises(pb.BracketStateError, match="with_participants"):
            pb.add_participant(b, _late())


def test_refused_while_draft() -> None:
    b = pb.generate_swiss(make_participants(8), rounds=3, state=pb.BracketState.DRAFT)
    with pytest.raises(pb.BracketStateError, match="with_participants"):
        pb.add_participant(b, _late())


def test_refused_once_the_final_round_is_paired() -> None:
    b = _play_round(pb.generate_swiss(make_participants(4), rounds=2))
    b = pb.advance_swiss_round(b)
    with pytest.raises(pb.BracketStateError, match="final"):
        pb.add_participant(b, _late())


def test_duplicate_and_withdrawn_ids_are_refused() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    with pytest.raises(pb.ValidationError, match="already"):
        pb.add_participant(b, Participant(id=3, name="Imposter", seed=99))
    b, _ = pb.withdraw(b, 3, WithdrawalPolicy.VOID_REMAINING)
    with pytest.raises(pb.ValidationError, match="reinstate"):
        pb.add_participant(b, Participant(id=3, name="Returner", seed=99))
    with pytest.raises(pb.ValidationError):  # seed 5 is taken
        pb.add_participant(b, Participant(id=99, name="Late", seed=5))


def test_one_event_with_the_round_context() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    before = len(b.events)
    b = pb.add_participant(
        b, _late(), audit=pb.Audit(by="to-1", note={"why": "arrived late"})
    )
    assert len(b.events) == before + 1
    ev = b.events[-1]
    assert ev.op == "add_participant"
    assert ev.target == 99
    assert ev.data == {"joined_after_round": 1}
    assert ev.audit.by == "to-1"
    restored = pb.bracket_from_json(pb.bracket_to_json(b))
    assert restored.events[-1].op == "add_participant"
    assert any(p.id == 99 for p in restored.participants)


def test_original_bracket_is_untouched() -> None:
    b = _play_round(pb.generate_swiss(make_participants(8), rounds=3))
    grown = pb.add_participant(b, _late())
    assert len(b.participants) == 8
    assert len(grown.participants) == 9
