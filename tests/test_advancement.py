from __future__ import annotations

import pybracket as pb
import pytest
from pybracket import AdvancementType, MatchStatus

from tests.helpers import make_participants


def test_report_result_advances_winner() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    semi = pb.get_ready_matches(bracket)[0]
    new = pb.report_result(bracket, semi.id, semi.participant1_id)
    # Original bracket is unchanged (immutable-ish API).
    assert pb.get_match(bracket, semi.id).status is MatchStatus.READY
    assert pb.get_match(new, semi.id).status is MatchStatus.COMPLETED
    final = [m for m in new.matches if m.round_number == 2][0]
    assert semi.participant1_id in (final.participant1_id, final.participant2_id)


def test_report_result_sets_loser_and_winner() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(bracket)[0]
    new = pb.report_result(bracket, m.id, m.participant1_id)
    updated = pb.get_match(new, m.id)
    assert updated.winner_id == m.participant1_id
    assert updated.loser_id == m.participant2_id
    assert updated.advancement_type is AdvancementType.RESULT


def test_invalid_winner_raises() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(bracket)[0]
    with pytest.raises(pb.InvalidResultError):
        pb.report_result(bracket, m.id, 999)


def test_unknown_match_raises() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    with pytest.raises(pb.MatchNotFoundError):
        pb.report_result(bracket, 9999, 1)


def test_double_report_raises() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(bracket)[0]
    bracket = pb.report_result(bracket, m.id, m.participant1_id)
    with pytest.raises(pb.BracketStateError):
        pb.report_result(bracket, m.id, m.participant2_id)


def test_forfeit_and_walkover_count_as_wins() -> None:
    bracket = pb.generate_round_robin(make_participants(4))
    m = pb.get_ready_matches(bracket)[0]
    bracket = pb.report_result(bracket, m.id, m.participant1_id, AdvancementType.FORFEIT)
    standings = {s.participant_id: s for s in pb.get_standings(bracket)}
    assert standings[m.participant1_id].wins == 1
    assert standings[m.participant1_id].advancement_type_counts.get(AdvancementType.FORFEIT) == 1


def test_metadata_attached_and_preserved() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(bracket)[0]
    bracket = pb.report_result(bracket, m.id, m.participant1_id, metadata={"game_id": "abc"})
    assert pb.get_match(bracket, m.id).metadata["game_id"] == "abc"


def test_invalid_advancement_type_raises() -> None:
    bracket = pb.generate_single_elim(make_participants(4))
    m = pb.get_ready_matches(bracket)[0]
    with pytest.raises(pb.InvalidResultError):
        pb.report_result(bracket, m.id, m.participant1_id, AdvancementType.BYE)


def test_bye_counts_tracked_separately() -> None:
    bracket = pb.generate_single_elim(make_participants(3))
    bye_match = [m for m in bracket.matches if m.status is MatchStatus.BYE][0]
    assert bye_match.advancement_type is AdvancementType.BYE
    assert bye_match.winner_id == 1  # top seed received the bye


# --- completion when the deciding result is not a normal win -------------------------------
#
# start.gg shipped fixes for events stuck "In Progress" after a bracket ended on a DQ/bye. The
# failure mode is a completion check that only recognises a plain reported win, so a bracket
# decided by a walkover, forfeit or bye never flips to complete and the winner never resolves.


def _play_until_decider(bracket: pb.Bracket) -> tuple[pb.Bracket, pb.Match]:
    """Play normally, stopping on the match that would complete the bracket.

    "Only one match is ready" is not the same as "this is the decider" — in a 4-player bracket
    the second semi-final is the sole ready match too. So probe: report a match on a throwaway
    copy and see whether the bracket completes.
    """
    while True:
        ready = pb.get_ready_matches(bracket)
        assert ready, "bracket is neither complete nor playable"
        m = ready[0]
        probe = pb.report_result(bracket, m.id, m.participant1_id)
        if pb.is_complete(probe):
            return bracket, m
        bracket = probe


@pytest.mark.parametrize(
    "advancement_type", [AdvancementType.FORFEIT, AdvancementType.WALKOVER]
)
@pytest.mark.parametrize("fmt", ["single_elim", "double_elim"])
def test_bracket_completes_when_the_final_result_is_a_forfeit_or_walkover(
    advancement_type: AdvancementType, fmt: str
) -> None:
    gen = pb.generate_single_elim if fmt == "single_elim" else pb.generate_double_elim
    bracket, decider = _play_until_decider(gen(make_participants(4)))

    winner = decider.participant1_id
    bracket = pb.report_result(bracket, decider.id, winner, advancement_type)

    assert pb.is_complete(bracket), f"{fmt} decided by {advancement_type.value} never completed"
    champion = pb.get_winner(bracket)
    assert champion is not None and champion.id == winner


def test_bracket_completes_when_the_final_result_is_a_bye() -> None:
    """A 3-player single elim where the final is reached by a bye: the bye is the last thing
    that resolves, and the bracket must still complete and name a champion."""
    bracket = pb.generate_single_elim(make_participants(3))
    for m in pb.get_ready_matches(bracket):
        bracket = pb.report_result(bracket, m.id, m.participant1_id)
    while not pb.is_complete(bracket):
        ready = pb.get_ready_matches(bracket)
        assert ready, "bracket is neither complete nor playable — stuck In-Progress"
        for m in ready:
            bracket = pb.report_result(bracket, m.id, m.participant1_id)
    assert pb.get_winner(bracket) is not None


def test_standings_format_completes_on_a_forfeit_finish() -> None:
    bracket = pb.generate_round_robin(make_participants(4))
    ready = pb.get_ready_matches(bracket)
    for m in ready[:-1]:
        bracket = pb.report_result(bracket, m.id, m.participant1_id)
    while not pb.is_complete(bracket):
        for m in pb.get_ready_matches(bracket):
            bracket = pb.report_result(
                bracket, m.id, m.participant1_id, AdvancementType.WALKOVER
            )
    assert pb.is_complete(bracket)
    assert pb.get_winner(bracket) is not None


# --- draft / publish lifecycle -------------------------------------------------------------


def test_cannot_report_on_draft_bracket() -> None:
    bracket = pb.generate_single_elim(make_participants(8))
    bracket.state = pb.BracketState.DRAFT
    match = pb.get_ready_matches(bracket)[0]
    with pytest.raises(pb.BracketStateError):
        pb.report_result(bracket, match.id, match.participant1_id)


def test_publish_bracket_starts_play() -> None:
    bracket = pb.generate_single_elim(make_participants(8))
    bracket.state = pb.BracketState.DRAFT
    published = pb.publish_bracket(bracket)
    assert published.state is pb.BracketState.PUBLISHED
    match = pb.get_ready_matches(published)[0]
    advanced = pb.report_result(published, match.id, match.participant1_id)
    assert pb.get_match(advanced, match.id).status is MatchStatus.COMPLETED


def test_publish_requires_draft_state() -> None:
    bracket = pb.generate_single_elim(make_participants(8))  # PUBLISHED on creation
    with pytest.raises(pb.BracketStateError):
        pb.publish_bracket(bracket)


def test_publish_preserves_gauntlet_choice_frontier() -> None:
    # Publishing must re-apply format hooks, or a dual round-choice gauntlet's opponent-choice
    # frontier is lost (a held match wrongly becomes ready).
    gauntlet = pb.generate_gauntlet(
        make_participants(7), style="dual", opponent_choice=True, choice_scope="round"
    )
    ready_before = {m.id for m in pb.get_ready_matches(gauntlet)}
    gauntlet.state = pb.BracketState.DRAFT
    published = pb.publish_bracket(gauntlet)
    assert {m.id for m in pb.get_ready_matches(published)} == ready_before


def test_report_on_unready_match_names_the_status() -> None:
    # A PENDING match's slots are empty, so without a status guard the error would be the
    # misleading "winner_id X is not a participant". Name the real problem instead.
    bracket = pb.generate_single_elim(make_participants(4))
    final = [m for m in bracket.matches if m.round_number == 2][0]
    with pytest.raises(pb.BracketStateError, match="not ready.*pending"):
        pb.report_result(bracket, final.id, 1)
