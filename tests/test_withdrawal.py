"""Participant withdrawal: the flag, the three policies, the preview, and reinstate.

See WITHDRAWAL_DESIGN.md. The headline is that a withdrawn player stops being *scheduled* —
everything else the policy does is materialized into the matches, so standings keep re-deriving
from the board and no ranking code learns a new input.
"""

from __future__ import annotations

import copy
from typing import Any

import pybracket as pb
import pytest
from pybracket import Bracket, WithdrawalPolicy

from tests.helpers import lower_seed_wins, make_participants, simulate

FORFEIT = WithdrawalPolicy.FORFEIT_REMAINING
VOID = WithdrawalPolicy.VOID_REMAINING
EXPUNGE = WithdrawalPolicy.EXPUNGE


def _play_ready(b: Bracket) -> Bracket:
    """Play everything playable. For Swiss that is exactly the frontier round."""
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, lower_seed_wins(b, m))
    return b


def _play_matchweek(b: Bracket, week: int = 1) -> Bracket:
    """A league's fixtures are *all* READY from the start, so 'play a round' has to name one."""
    for m in [m for m in b.matches if m.metadata.get("matchweek") == week]:
        b = pb.report_result(b, m.id, lower_seed_wins(b, m))
    return b


def _swiss_through_round(n: int = 8, rounds: int = 4, through: int = 1) -> Bracket:
    b = pb.generate_swiss(make_participants(n), rounds=rounds)
    for _ in range(through):
        b = _play_ready(b)
        if pb.get_ready_matches(b) == [] and not pb.is_complete(b):
            b = pb.advance_swiss_round(b)
    return b


def _paired_ids(b: Bracket, round_number: int) -> set[Any]:
    out: set[Any] = set()
    for m in b.matches:
        if m.round_number == round_number:
            out |= {pid for pid in (m.participant1_id, m.participant2_id) if pid is not None}
    return out


def _matches_of(b: Bracket, pid: Any) -> list[Any]:
    return [m for m in b.matches if pid in (m.participant1_id, m.participant2_id)]


# --------------------------------------------------------------------------------------
# The Swiss bug this exists to fix
# --------------------------------------------------------------------------------------


def test_a_withdrawn_player_is_not_paired_into_the_next_round() -> None:
    """The bug: advance_swiss_round paired from bracket.participants unconditionally.

    Every later round handed the departed player another opponent, and each forfeit was a real
    result, so they kept accruing a record they had not earned.
    """
    b = _swiss_through_round(through=1)
    assert 3 in _paired_ids(b, 2)

    b, _ = pb.withdraw(b, 3, FORFEIT)
    b = _play_ready(b)
    b = pb.advance_swiss_round(b)

    assert 3 not in _paired_ids(b, 3)


def test_a_withdrawn_player_stops_polluting_their_opponents_buchholz() -> None:
    """Why the pairing fix matters beyond tidiness: Buchholz sums *opponents'* scores.

    A phantom opponent accruing forfeit losses every round drags down the tiebreaker of everyone
    who ever faced them. Nobody should be paired against them again, so nobody's Buchholz can move
    because of them again.
    """
    b = _swiss_through_round(through=1)
    b, _ = pb.withdraw(b, 3, FORFEIT)
    b = _play_ready(b)
    b = pb.advance_swiss_round(b)

    played_after = [m for m in _matches_of(b, 3) if m.round_number > 2]
    assert played_after == []


def test_the_field_shrinks_so_the_bye_follows_the_parity() -> None:
    """Withdrawing from an even field leaves an odd one, which needs a bye."""
    b = _swiss_through_round(n=8, through=1)
    b, _ = pb.withdraw(b, 3, FORFEIT)
    b = _play_ready(b)
    b = pb.advance_swiss_round(b)

    round3 = [m for m in b.matches if m.round_number == 3]
    assert len(_paired_ids(b, 3)) == 7
    assert sum(1 for m in round3 if m.participant2_id is None) == 1


def test_withdrawing_does_not_touch_the_rounds_they_played() -> None:
    b = _swiss_through_round(through=2)
    before = [(m.id, m.winner_id) for m in _matches_of(b, 3) if m.winner_id is not None]
    assert before

    b, _ = pb.withdraw(b, 3, FORFEIT)
    after = [(m.id, m.winner_id) for m in _matches_of(b, 3) if m.round_number <= 2]
    assert after == before


# --------------------------------------------------------------------------------------
# The policies
# --------------------------------------------------------------------------------------


def test_forfeit_remaining_gives_every_remaining_opponent_a_win() -> None:
    lg = pb.generate_league(make_participants(6))
    b, _ = pb.withdraw(lg, 3, FORFEIT)

    theirs = _matches_of(b, 3)
    assert all(m.status is pb.MatchStatus.COMPLETED for m in theirs)
    assert all(m.advancement_type is pb.AdvancementType.FORFEIT for m in theirs)
    assert all(m.loser_id == 3 for m in theirs)


def test_a_forfeit_is_a_win_and_a_loss_and_nothing_else() -> None:
    """The library names no stat. A nominal scoreline is a rulebook's opinion, not a fact."""
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)

    assert all(m.stats == {} for m in _matches_of(b, 3))


def test_void_remaining_credits_nobody() -> None:
    lg = pb.generate_league(make_participants(6))
    b, _ = pb.withdraw(lg, 3, VOID)

    theirs = _matches_of(b, 3)
    assert all(m.status is pb.MatchStatus.NOT_NEEDED for m in theirs)
    assert all(m.winner_id is None and m.advancement_type is None for m in theirs)


@pytest.mark.parametrize("policy", [FORFEIT, VOID, EXPUNGE])
def test_the_season_can_end_again(policy: WithdrawalPolicy) -> None:
    """A dropped team's fixtures sat READY forever, so is_complete() never returned True."""
    lg = pb.generate_league(make_participants(6))
    b, _ = pb.withdraw(lg, 3, policy)
    b = simulate(b)

    assert pb.is_complete(b)
    assert b.state is pb.BracketState.COMPLETE


def test_void_leaves_the_table_with_uneven_games_played() -> None:
    """Which is the whole reason a caller picks it — and is theirs to render."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, VOID)
    b = simulate(b)

    played = {s.participant_id: s.wins + s.losses + s.draws for s in pb.get_standings(b)}
    assert played[3] < played[1]


def test_forfeit_keeps_everyone_on_the_same_games_played() -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    b = simulate(b)

    played = {s.participant_id: s.wins + s.losses + s.draws for s in pb.get_standings(b)}
    assert len(set(played.values())) == 1


# --------------------------------------------------------------------------------------
# Caller-supplied stats
# --------------------------------------------------------------------------------------


def test_supplied_stats_follow_the_withdrawn_side_not_the_match_slot() -> None:
    """The trap: report_result's tuple sugar is (participant1, participant2).

    A withdrawing team is participant1 in some fixtures and participant2 in others, so a fixed
    ordering would credit the withdrawn side with the opponent's numbers in half of them.
    """
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT, stats={"runs": (0, 9)})

    theirs = _matches_of(b, 3)
    assert len({m.participant1_id for m in theirs}) > 1  # they are on both sides of the slot
    for m in theirs:
        assert m.stats["runs"][3] == 0.0
        assert m.stats["runs"][_other(m, 3)] == 9.0


def _other(m: Any, pid: Any) -> Any:
    return m.participant2_id if m.participant1_id == pid else m.participant1_id


def test_a_per_id_stats_dict_is_refused() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.InvalidResultError, match="differs from match to match"):
        pb.withdraw(lg, 3, FORFEIT, stats={"runs": {3: 0, 1: 9}})


def test_voiding_has_nothing_to_attach_stats_to() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.InvalidResultError, match="credits nobody"):
        pb.withdraw(lg, 3, VOID, stats={"runs": (0, 9)})


# --------------------------------------------------------------------------------------
# Other formats
# --------------------------------------------------------------------------------------


def test_elimination_forfeits_the_one_live_match_and_cascades() -> None:
    """A withdrawn entrant occupies exactly one live match; the rest of their path is empty.

    There is nobody to award a forfeit to in a match whose other slot is still waiting, so the
    policy leaves it alone — and forfeiting the live one fills it with whoever really plays there.
    """
    se = pb.generate_single_elim(make_participants(8))
    b, _ = pb.withdraw(se, 3, FORFEIT)

    settled = [m for m in _matches_of(se, 3) if m.status is pb.MatchStatus.READY]
    assert len(settled) == 1
    done = pb.get_match(b, settled[0].id)
    assert done.advancement_type is pb.AdvancementType.FORFEIT
    assert done.loser_id == 3
    assert pb.get_winner(simulate(b)) is not None


def test_a_partial_series_comes_back_as_a_signal_rather_than_vanishing() -> None:
    lg = pb.generate_league(make_participants(4))
    lg = pb.set_best_of(lg, 3)
    m = _matches_of(lg, 3)[0]
    lg = pb.report_game(lg, m.id, 3)

    b, signals = pb.withdraw(lg, 3, FORFEIT)

    assert [s.match_id for s in signals] == [m.id]
    assert signals[0].metadata["withdrawal"] == "series_voided"
    assert pb.get_match(b, m.id).games == []


def test_withdrawing_from_a_draft_is_refused() -> None:
    lg = pb.generate_league(make_participants(4), state=pb.BracketState.DRAFT)
    with pytest.raises(pb.BracketStateError, match="regenerate without them"):
        pb.withdraw(lg, 3, FORFEIT)


def test_withdrawing_twice_is_refused() -> None:
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    with pytest.raises(pb.BracketStateError, match="already withdrawn"):
        pb.withdraw(b, 3, FORFEIT)


def test_withdrawing_a_stranger_is_refused() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.withdraw(lg, 99, FORFEIT)


# --------------------------------------------------------------------------------------
# The preview
# --------------------------------------------------------------------------------------


def test_the_preview_touches_nothing() -> None:
    lg = pb.generate_league(make_participants(6))
    before = pb.bracket_to_dict(lg)
    pb.withdrawal_impact(lg, 3, FORFEIT)

    assert pb.bracket_to_dict(lg) == before


@pytest.mark.parametrize("policy", [FORFEIT, VOID])
def test_the_preview_names_exactly_what_the_act_touches(policy: WithdrawalPolicy) -> None:
    """They run the same code, so they cannot drift."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    impact = pb.withdrawal_impact(lg, 3, policy)
    b, _ = pb.withdraw(lg, 3, policy)

    assert impact.unplayed == b.events[-1].data["matches"]
    assert impact.played == [m.id for m in _matches_of(lg, 3) if m.winner_id is not None]


def test_the_preview_counts_the_free_wins_a_forfeit_hands_out() -> None:
    lg = pb.generate_league(make_participants(4))
    impact = pb.withdrawal_impact(lg, 3, FORFEIT)

    assert impact.opponents_affected == {1: 1, 2: 1, 4: 1}


def test_voiding_hands_out_no_free_wins() -> None:
    lg = pb.generate_league(make_participants(4))
    assert pb.withdrawal_impact(lg, 3, VOID).opponents_affected == {}


def test_the_preview_shows_the_table_moving() -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    impact = pb.withdrawal_impact(lg, 1, FORFEIT)

    assert impact.standings_delta
    assert all(before != after for before, after in impact.standings_delta.values())


def test_a_participant_with_nothing_left_to_play_is_a_noop() -> None:
    lg = simulate(pb.generate_league(make_participants(4)))
    impact = pb.withdrawal_impact(lg, 3, FORFEIT)

    assert impact.is_noop
    assert impact.unplayed == []


# --------------------------------------------------------------------------------------
# Reinstate
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("policy", [FORFEIT, VOID, EXPUNGE])
def test_reinstating_puts_the_board_back(policy: WithdrawalPolicy) -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, policy)
    back, _ = pb.reinstate(b, 3)

    assert _board(back) == _board(lg)
    assert not pb.get_participant(back, 3).withdrawn


def _board(b: Bracket) -> Any:
    d = pb.bracket_to_dict(b)
    d.pop("events")
    d.pop("seq")  # a version number: it moves with every operation, the board need not
    return d


def test_reinstating_leaves_the_withdrawal_in_the_history() -> None:
    """The log is append-only: it records what happened, not what is currently true."""
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    b, _ = pb.reinstate(b, 3)

    assert [e.op for e in b.events][-2:] == ["withdraw", "reinstate"]


def test_a_player_can_withdraw_again_after_being_reinstated() -> None:
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    b, _ = pb.reinstate(b, 3)
    b, _ = pb.withdraw(b, 3, VOID)
    b, _ = pb.reinstate(b, 3)

    assert not pb.get_participant(b, 3).withdrawn
    assert [e.op for e in b.events].count("withdraw") == 2


def test_reinstating_reads_the_policy_off_the_log_not_the_board() -> None:
    """VOID is identifiable on the board; FORFEIT is not — it looks exactly like a no-show.

    A policy-dependent reinstate that worked for one and not the other would be worse than none,
    which is why the log had to land first.
    """
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    assert b.events[-1].data["policy"] == "forfeit_remaining"

    back, _ = pb.reinstate(b, 3)
    assert all(m.status is pb.MatchStatus.READY for m in _matches_of(back, 3))


def test_a_withdrawal_forfeit_is_undone_but_a_real_no_show_is_kept() -> None:
    """The reason reinstate cannot just unwind their forfeits: it would discard a real one."""
    lg = pb.generate_league(make_participants(6))
    no_show = _matches_of(lg, 3)[0]
    lg = pb.report_result(lg, no_show.id, _other(no_show, 3), pb.AdvancementType.FORFEIT)

    b, _ = pb.withdraw(lg, 3, FORFEIT)
    back, _ = pb.reinstate(b, 3)

    kept = pb.get_match(back, no_show.id)
    assert kept.advancement_type is pb.AdvancementType.FORFEIT
    assert kept.loser_id == 3


def test_reinstating_over_an_edited_match_is_refused() -> None:
    lg = pb.generate_league(make_participants(6))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    touched = b.events[-1].data["matches"][0]
    b, _ = pb.unwind_result(b, touched)
    b = pb.report_result(b, touched, 3)

    with pytest.raises(pb.BracketStateError, match="no longer as the withdrawal"):
        pb.reinstate(b, 3)


def test_reinstating_without_a_withdrawal_on_record_is_refused() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.BracketStateError, match="has not withdrawn"):
        pb.reinstate(lg, 3)


def test_reinstating_a_hand_set_flag_is_refused() -> None:
    """The flag is not the record. Without the log there is nothing to put back."""
    lg = pb.generate_league(make_participants(4))
    pb.get_participant(lg, 3).withdrawn = True

    with pytest.raises(pb.BracketStateError, match="No withdrawal on record"):
        pb.reinstate(lg, 3)


def test_reinstating_into_paired_swiss_rounds_is_refused_without_a_policy() -> None:
    """Handing the forfeit win back moves the standings later rounds were paired from, and no
    pointer links back to them — the SwissEditPolicy problem, not a new one. So it refuses until
    the organizer says what should become of those rounds, rather than picking for them."""
    b = _swiss_through_round(through=1)
    b, _ = pb.withdraw(b, 3, FORFEIT)
    b = _play_ready(b)
    b = pb.advance_swiss_round(b)

    with pytest.raises(pb.BracketStateError, match=r"swiss_policy="):
        pb.reinstate(b, 3)


def test_reinstating_a_swiss_withdrawal_before_the_next_pairing_works() -> None:
    b = _swiss_through_round(through=1)
    b, _ = pb.withdraw(b, 3, FORFEIT)
    back, _ = pb.reinstate(b, 3)

    assert not pb.get_participant(back, 3).withdrawn
    assert 3 in _paired_ids(back, 2)


def test_reinstating_signals_the_forfeits_it_cleared() -> None:
    """Those results were on the board and are not any more, which is what a signal is for."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    forfeited = {m.id for m in _matches_of(lg, 3) if m.status is pb.MatchStatus.READY}
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    _, signals = pb.reinstate(b, 3)

    assert {s.match_id for s in signals} == forfeited


# --- Reinstating into a Swiss event that paired on without them ---


def _swiss_withdrawn_then_paired(extra_rounds: int = 0) -> Bracket:
    """Withdraw 3 with round 2 paired, then let the event carry on in their absence."""
    b = _swiss_through_round(through=1)  # round 1 played, round 2 paired
    b, _ = pb.withdraw(b, 3, FORFEIT)  # their round-2 match becomes a forfeit
    b = _play_ready(b)
    b = pb.advance_swiss_round(b)  # round 3 paired, from a field without them
    for _ in range(extra_rounds):
        b = _play_ready(b)
        if not pb.is_complete(b):
            b = pb.advance_swiss_round(b)
    return b


def test_keep_leaves_the_later_pairings_exactly_as_they_are() -> None:
    """The correction only moves the standings; the player rejoins at the next unpaired round."""
    b = _swiss_withdrawn_then_paired()
    before = {m.id: (m.participant1_id, m.participant2_id) for m in b.matches if m.round_number == 3}

    back, _ = pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.KEEP)

    after = {m.id: (m.participant1_id, m.participant2_id) for m in back.matches if m.round_number == 3}
    assert after == before
    assert 3 not in _paired_ids(back, 3)
    assert not pb.get_participant(back, 3).withdrawn


def test_regenerate_unplayed_pairs_them_back_into_the_trailing_rounds() -> None:
    """Also pins an ordering trap: the pairing filter skips the withdrawn, so if reinstate did not
    clear the flag *before* re-pairing, this would regenerate the round and leave them out again —
    the exact bug the whole withdrawal feature was built to fix, reintroduced by its own undo."""
    b = _swiss_withdrawn_then_paired(extra_rounds=1)  # round 3 played, round 4 paired
    played = {m.id: m.winner_id for m in b.matches if m.round_number == 3}

    back, _ = pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.REGENERATE_UNPLAYED)

    assert 3 in _paired_ids(back, 4)
    assert {m.id: m.winner_id for m in back.matches if m.round_number == 3} == played


def test_regenerate_tears_up_the_played_rounds_and_signals_what_it_destroyed() -> None:
    b = _swiss_withdrawn_then_paired(extra_rounds=1)
    destroyed = {
        m.id
        for m in b.matches
        if m.round_number == 3 and m.advancement_type is pb.AdvancementType.RESULT
    }
    assert destroyed

    back, signals = pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.REGENERATE)

    assert max(m.round_number for m in back.matches) == 2
    assert destroyed <= {s.match_id for s in signals}


def test_the_organizer_finishes_the_round_and_the_event_carries_on() -> None:
    """A pure unwind leaves the reinstated match unplayed, so nothing can be paired from it yet —
    reinstate stops there rather than pairing a round out of an unfinished one."""
    b = _swiss_withdrawn_then_paired()
    back, _ = pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.REGENERATE)
    assert max(m.round_number for m in back.matches) == 2

    back = _play_ready(back)
    back = pb.advance_swiss_round(back)

    assert 3 in _paired_ids(back, 3)


def test_swap_has_no_meaning_for_a_reinstatement() -> None:
    """It trades two entrants' later paths when a result changes hands. Reinstating un-plays the
    match instead, and the player coming back has no later pairings to trade."""
    b = _swiss_withdrawn_then_paired()
    with pytest.raises(pb.BracketStateError, match="SWAP"):
        pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.SWAP)


def test_a_swiss_policy_is_refused_where_nothing_pairs_from_standings() -> None:
    """Not pedantry: REGENERATE would happily drop every league round after the withdrawal."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, FORFEIT)

    with pytest.raises(pb.BracketStateError, match="only meaningful for a Swiss"):
        pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.REGENERATE)


def test_the_swiss_policy_rides_in_the_log() -> None:
    """The part a TO would have to explain, so the log carries it rather than a bare re-pairing."""
    b = _swiss_withdrawn_then_paired()
    back, _ = pb.reinstate(b, 3, swiss_policy=pb.SwissEditPolicy.REGENERATE)

    assert back.events[-1].op == "reinstate"
    assert back.events[-1].data["swiss_policy"] == "regenerate"


def test_a_reinstatement_that_needed_no_policy_records_none() -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    back, _ = pb.reinstate(b, 3)

    assert "swiss_policy" not in back.events[-1].data


# --------------------------------------------------------------------------------------
# The flag survives the places that rebuild a Participant
# --------------------------------------------------------------------------------------


def test_the_flag_survives_a_round_trip() -> None:
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    back = pb.bracket_from_dict(pb.bracket_to_dict(b))

    assert pb.get_participant(back, 3).withdrawn


def test_a_payload_without_the_flag_loads_as_still_competing() -> None:
    lg = pb.generate_league(make_participants(4))
    d = pb.bracket_to_dict(lg)
    for p in d["participants"]:
        p.pop("withdrawn")

    assert not any(p.withdrawn for p in pb.bracket_from_dict(d).participants)


def test_reseeding_carries_the_flag() -> None:
    """reseed() regenerates rather than mutating, rebuilding each Participant field by field."""
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, VOID)
    b = pb.reseed(b, [4, 3, 2, 1])

    assert pb.get_participant(b, 3).withdrawn


def test_the_flag_survives_a_phase_build() -> None:
    """The third rebuild site, and the easiest to miss.

    Building a phase reseeds its entrants 1..N, constructing each Participant field by field — so
    a field nobody remembered to name is silently dropped on the way into the bracket. Phase 0 is
    seeded from the raw field rather than from a phase's finishers, so it is the path that still
    hands a withdrawn entrant to _reseed (a later phase skips them instead; see the leak test).
    """
    field = make_participants(4)
    field[0].withdrawn = True

    t = pb.generate_tournament(field, phases=[pb.PhaseSpec("rr", "round_robin")])

    assert pb.get_participant(t.phases[0].brackets[0], 1).withdrawn


def test_standings_carry_the_flag_so_a_table_needs_no_second_lookup() -> None:
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, VOID)

    assert {s.participant_id for s in pb.get_standings(b) if s.withdrawn} == {3}


# --------------------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------------------


def test_withdrawing_is_one_event_however_many_fixtures_it_forfeits() -> None:
    lg = pb.generate_league(make_participants(8))
    b, _ = pb.withdraw(lg, 3, FORFEIT, audit=pb.Audit(by="matt", at="2026-03-01", note="folded"))

    assert [e.op for e in b.events].count("withdraw") == 1
    e = b.events[-1]
    assert e.target == 3
    assert e.audit.by == "matt"
    assert len(e.data["matches"]) == 7


def test_the_preview_records_nothing() -> None:
    lg = pb.generate_league(make_participants(4))
    pb.withdrawal_impact(lg, 3, FORFEIT)

    assert "withdraw" not in [e.op for e in lg.events]


def test_withdrawal_never_invents_a_timestamp() -> None:
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    b, _ = pb.reinstate(b, 3)

    assert all(e.audit.at is None for e in b.events)


# --------------------------------------------------------------------------------------
# Expunge: the policy that reaches backwards
# --------------------------------------------------------------------------------------


def _table(b: Bracket) -> list[Any]:
    return [s.participant_id for s in pb.get_standings(b)]


@pytest.mark.parametrize("fmt", ["round_robin", "league"])
def test_expunge_removes_them_and_every_match_they_appear_in(fmt: str) -> None:
    gen = pb.generate_league if fmt == "league" else pb.generate_round_robin
    b, _ = pb.withdraw(_play_matchweek(gen(make_participants(6))), 3, EXPUNGE)

    assert [p.id for p in b.participants] == [1, 2, 4, 5, 6]
    assert _matches_of(b, 3) == []


def test_an_expunged_team_has_no_row_in_the_table() -> None:
    """The Settled requirement, and the reason expunge removes rather than marks: a row is built
    for every id in bracket.participants, so anything short of removal leaves them in the table."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)

    assert 3 in _table(lg)
    assert 3 not in _table(b)


def test_expunge_takes_back_the_win_a_team_earned_against_them() -> None:
    """The sharp edge: this rewrites a record belonging to somebody who did nothing wrong."""
    lg = pb.generate_league(make_participants(4))
    m = _matches_of(lg, 3)[0]
    beat_them = _other(m, 3)
    lg = pb.report_result(lg, m.id, beat_them)
    lg = simulate(lg)

    before = {s.participant_id: s.wins for s in pb.get_standings(lg)}
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    after = {s.participant_id: s.wins for s in pb.get_standings(b)}

    assert after[beat_them] == before[beat_them] - 1


def test_expunge_leaves_the_rest_of_the_season_alone() -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    others = {m.id: (m.winner_id, m.status) for m in lg.matches if not _in_match(m, 3)}
    b, _ = pb.withdraw(lg, 3, EXPUNGE)

    assert {m.id: (m.winner_id, m.status) for m in b.matches} == others


def _in_match(m: Any, pid: Any) -> bool:
    return pid in (m.participant1_id, m.participant2_id)


def test_the_rounds_stop_referencing_the_matches_that_left() -> None:
    """Round.match_ids is a second index into the board, and a dangling id there is a crash
    waiting for whoever renders a schedule."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)

    live = {m.id for m in b.matches}
    assert all(mid in live for r in b.rounds for mid in r.match_ids)


def test_every_removed_match_comes_back_as_a_signal_carrying_its_metadata() -> None:
    """The caller's rows for these are now orphaned, and signals are how they are told to scrub."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    theirs = _matches_of(lg, 3)
    b, signals = pb.withdraw(lg, 3, EXPUNGE)

    assert sorted(s.match_id for s in signals) == sorted(m.id for m in theirs)
    assert all(s.metadata["withdrawal"] == "expunged" for s in signals)
    assert all(s.metadata["matchweek"] for s in signals)


def test_expunge_has_nothing_to_attach_stats_to() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.InvalidResultError, match="erases the record"):
        pb.withdraw(lg, 3, EXPUNGE, stats={"runs": (0, 9)})


# --- Scope: where erasing a played result would not mean anything ---


def _elimination(fmt: str) -> Bracket:
    if fmt == "gauntlet":
        return pb.generate_gauntlet(make_participants(8), style="single")
    gen = getattr(pb, f"generate_{fmt}")
    return gen(make_participants(8))  # type: ignore[no-any-return]


@pytest.mark.parametrize("fmt", ["single_elim", "double_elim", "gauntlet"])
def test_expunge_is_refused_for_elimination_and_names_the_alternative(fmt: str) -> None:
    """You cannot un-play a bracket somebody advanced through: the slots the expunged entrant
    vacated were filled by real people who then played real matches."""
    with pytest.raises(pb.BracketStateError, match="FORFEIT_REMAINING"):
        pb.withdraw(_elimination(fmt), 3, EXPUNGE)


def test_expunge_is_refused_for_swiss_and_names_the_missing_policy() -> None:
    b = _swiss_through_round(through=1)
    with pytest.raises(pb.BracketStateError, match="SwissEditPolicy"):
        pb.withdraw(b, 3, EXPUNGE)


def test_the_preview_refuses_what_the_act_refuses() -> None:
    """Rather than reporting an impact that could never happen."""
    with pytest.raises(pb.BracketStateError):
        pb.withdrawal_impact(pb.generate_single_elim(make_participants(8)), 3, EXPUNGE)


# --- The preview ---


def test_the_preview_counts_the_results_expunge_takes_back() -> None:
    """Not free wins handed out, as with a forfeit — results taken away from people who played."""
    lg = simulate(pb.generate_league(make_participants(4)))
    impact = pb.withdrawal_impact(lg, 3, EXPUNGE)

    assert impact.opponents_affected == {1: 1, 2: 1, 4: 1}
    assert impact.played == [m.id for m in _matches_of(lg, 3)]


def test_expunge_is_never_a_noop_even_with_nothing_left_to_play() -> None:
    """A finished season is a no-op for the settling policies and not for this one: it still
    takes them out of the field, which moves the table."""
    lg = simulate(pb.generate_league(make_participants(4)))

    assert pb.withdrawal_impact(lg, 3, FORFEIT).is_noop
    assert not pb.withdrawal_impact(lg, 3, EXPUNGE).is_noop


def test_the_preview_lists_every_game_log_expunge_destroys_not_just_part_played_ones() -> None:
    """The other policies discard only a series that was mid-flight, so their signals are the
    whole story. Expunge takes finished series too, and reading it off the signals — which it
    emits per removed match — would report every match as a voided series."""
    lg = pb.set_best_of(pb.generate_league(make_participants(4)), 3)
    m = _matches_of(lg, 3)[0]
    lg = pb.report_game(lg, m.id, 3)
    lg = pb.report_game(lg, m.id, 3)  # clinches the BO3: a finished series, not a partial one

    assert pb.get_match(lg, m.id).status is pb.MatchStatus.COMPLETED
    assert m.id not in pb.withdrawal_impact(lg, 3, FORFEIT).series_voided
    assert pb.withdrawal_impact(lg, 3, EXPUNGE).series_voided == [m.id]


def test_the_preview_reports_where_everyone_else_lands_not_the_expunged() -> None:
    """They have no rank afterwards, and 'removed' has no honest integer."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    impact = pb.withdrawal_impact(lg, 1, EXPUNGE)

    assert impact.standings_delta
    assert 1 not in impact.standings_delta


# --- The snapshot ---


def test_reinstating_gives_back_the_result_expunge_took() -> None:
    lg = pb.generate_league(make_participants(4))
    m = _matches_of(lg, 3)[0]
    beat_them = _other(m, 3)
    lg = pb.report_result(lg, m.id, beat_them, stats={"runs": (9, 2)})

    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    back, _ = pb.reinstate(b, 3)

    restored = pb.get_match(back, m.id)
    assert restored.winner_id == beat_them
    assert restored.loser_id == 3
    assert restored.stats == pb.get_match(lg, m.id).stats


def test_the_snapshot_survives_the_callers_storage() -> None:
    """The caller owns persistence, so a season will be saved between withdrawing and changing
    their mind. Undo that only works in memory is undo that stops working when somebody saves."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)

    reloaded = pb.bracket_from_json(pb.bracket_to_json(b))
    back, _ = pb.reinstate(reloaded, 3)
    assert _board(back) == _board(lg)


def test_restored_stat_keys_come_back_as_participant_ids_not_strings() -> None:
    """JSON keys objects by string, and `_coerce_bracket_stat_ids` only walks bracket.matches on
    load — never the snapshots parked in bracket.events. Without the coercion this restores
    {"runs": {"1": 9.0}} against participant 1, and every stat tiebreaker silently reads zero."""
    lg = pb.generate_league(make_participants(4))
    m = _matches_of(lg, 3)[0]
    lg = pb.report_result(lg, m.id, _other(m, 3), stats={"runs": (9, 2)})

    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    back, _ = pb.reinstate(pb.bracket_from_json(pb.bracket_to_json(b)), 3)

    assert all(isinstance(k, int) for k in pb.get_match(back, m.id).stats["runs"])


def test_an_expunged_team_can_withdraw_again_after_being_reinstated() -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    b, _ = pb.reinstate(b, 3)
    b, _ = pb.withdraw(b, 3, FORFEIT)

    assert pb.get_participant(b, 3).withdrawn
    assert [e.op for e in b.events][-3:] == ["withdraw", "reinstate", "withdraw"]


def test_reinstating_over_a_readded_participant_is_refused() -> None:
    """Restoring on top of them would add them a second time."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    b.participants.append(pb.Participant(id=3, seed=3, name="Team 3"))

    with pytest.raises(pb.BracketStateError, match="a second time"):
        pb.reinstate(b, 3)


def test_reinstating_over_a_readded_match_is_refused() -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    gone = _matches_of(lg, 3)[0]
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    b.matches.append(copy.deepcopy(gone))

    with pytest.raises(pb.BracketStateError, match="a second time"):
        pb.reinstate(b, 3)


def test_an_expunge_event_with_no_snapshot_is_refused() -> None:
    """Nothing on the board can rebuild an erased result, so there is no falling back to a guess."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    b.events[-1].data.pop("snapshot")

    with pytest.raises(pb.BracketStateError, match="no snapshot"):
        pb.reinstate(b, 3)


# --- Composition ---


def test_expunging_one_team_and_forfeiting_another_composes_in_either_order() -> None:
    """Including the match they played each other. Expunged means the games go, so 3's match
    against 5 is gone from 5's record too, whichever decision the organizer made first."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))

    first, _ = pb.withdraw(lg, 3, EXPUNGE)
    first, _ = pb.withdraw(first, 5, FORFEIT)

    second, _ = pb.withdraw(lg, 5, FORFEIT)
    second, _ = pb.withdraw(second, 3, EXPUNGE)

    assert _board(first) == _board(second)
    assert _matches_of(first, 3) == []
    assert pb.get_participant(first, 5).withdrawn


def test_two_expunged_teams_can_each_be_reinstated() -> None:
    """Each snapshot restores its own, so undoing them is not order-locked either."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    b, _ = pb.withdraw(b, 5, EXPUNGE)

    five_first, _ = pb.reinstate(b, 5)
    five_first, _ = pb.reinstate(five_first, 3)
    three_first, _ = pb.reinstate(b, 3)
    three_first, _ = pb.reinstate(three_first, 5)

    assert _board(five_first) == _board(lg)
    assert _board(three_first) == _board(lg)


def test_reinstating_one_of_two_expunged_teams_holds_back_their_match() -> None:
    """Found by check_invariants: reinstating 3 while 5 was still gone brought back 3 v 5 as a
    READY fixture against a team not in the league. It now waits until 5 is back too."""
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, EXPUNGE)
    b, _ = pb.withdraw(b, 5, EXPUNGE)

    three, _ = pb.reinstate(b, 3)
    pb.check_invariants(three)
    assert not any(5 in (m.participant1_id, m.participant2_id) for m in three.matches)
    assert three.events[-1].data["deferred"]

    both, _ = pb.reinstate(three, 5)
    pb.check_invariants(both)
    assert _board(both) == _board(lg)
    assert both.events[-1].data["recovered"] == three.events[-1].data["deferred"]

    # And it survives a save in between, as undo must.
    reloaded, _ = pb.reinstate(pb.bracket_from_json(pb.bracket_to_json(three)), 5)
    assert _board(reloaded) == _board(lg)


# --------------------------------------------------------------------------------------
# Multi-stage: the qualification leak, and the gate
# --------------------------------------------------------------------------------------


def _season_playoffs(n: int = 8, cut: int = 4) -> pb.Tournament:
    return pb.generate_tournament(
        make_participants(n),
        phases=[
            pb.PhaseSpec("season", "league"),
            pb.PhaseSpec(
                "playoffs",
                "single_elim",
                entrants=pb.Qualification(sources=pb.top("season", cut)),
            ),
        ],
    )


def _play_season(t: pb.Tournament) -> pb.Tournament:
    t = copy.deepcopy(t)
    t.phases[0].brackets[0] = simulate(t.phases[0].brackets[0])
    return t


def _cut_ids(t: pb.Tournament) -> list[Any]:
    return [p.id for p in t.phases[1].brackets[0].participants]


def test_a_withdrawn_team_does_not_qualify_and_the_next_finisher_is_promoted() -> None:
    """The leak: _source_finishers resolved qualifiers by id out of t.participants, so a team
    that folded in March was still built into the playoff bracket in May."""
    t = _season_playoffs(n=8, cut=4)
    t, _ = pb.withdraw_participant(t, 2, VOID)
    t = _play_season(t)

    t = pb.draft_phase(t, "playoffs")

    assert 2 not in _cut_ids(t)
    assert 5 in _cut_ids(t)  # skip-and-promote: the next finisher takes the slot
    assert len(_cut_ids(t)) == 4


def test_expunging_leaves_the_entry_marked_but_the_phase_bracket_empty_of_them() -> None:
    """The two lists say different things on purpose. The phase bracket is the board, and expunge
    takes them off it; t.participants is the entry list, and the mark there is what stops them
    qualifying — so it has to survive being struck from the season they were struck from."""
    t = _play_season(_season_playoffs(n=8, cut=4))
    t, _ = pb.withdraw_participant(t, 2, EXPUNGE)

    assert next(p for p in t.participants if p.id == 2).withdrawn
    assert 2 not in [p.id for p in t.phases[0].brackets[0].participants]
    assert 2 not in _table(t.phases[0].brackets[0])


def test_an_expunged_team_does_not_qualify_either() -> None:
    t = _play_season(_season_playoffs(n=8, cut=4))
    t, _ = pb.withdraw_participant(t, 2, EXPUNGE)

    assert _cut_ids(pb.draft_phase(t, "playoffs")) == [1, 3, 4, 5]


def test_promotion_lands_in_a_draft_the_organizer_can_still_overrule() -> None:
    """Promotion is a proposal, not a fait accompli — draft_phase is the review hook that already
    existed, so backfill needed no new surface."""
    t = _play_season(_season_playoffs(n=8, cut=4))
    t, _ = pb.withdraw_participant(t, 2, VOID)

    auto = pb.draft_phase(t, "playoffs")
    assert auto.phases[1].state is pb.BracketState.DRAFT
    assert _cut_ids(auto) == [1, 3, 4, 5]

    manual = pb.draft_phase(t, "playoffs", new_seed_order=[5, 4, 3, 1])
    assert _cut_ids(manual) == [5, 4, 3, 1]
    assert [p.seed for p in manual.phases[1].brackets[0].participants] == [1, 2, 3, 4]


def test_withdrawing_applies_the_policy_to_the_phase_in_flight() -> None:
    t = _season_playoffs()
    t, _ = pb.withdraw_participant(t, 2, FORFEIT)

    season = t.phases[0].brackets[0]
    theirs = [m for m in season.matches if 2 in (m.participant1_id, m.participant2_id)]
    assert all(m.advancement_type is pb.AdvancementType.FORFEIT for m in theirs)
    assert pb.is_complete(simulate(season))


def test_the_entry_is_marked_on_the_tournament_and_the_phase_bracket() -> None:
    t = _season_playoffs()
    t, _ = pb.withdraw_participant(t, 2, VOID)

    assert next(p for p in t.participants if p.id == 2).withdrawn
    assert pb.get_participant(t.phases[0].brackets[0], 2).withdrawn


def test_withdrawing_is_refused_while_a_dependent_phase_is_live() -> None:
    """Silently rebuilding a bracket people are playing in is what this library exists not to do."""
    t = pb.advance_phase(_play_season(_season_playoffs()), "playoffs")

    with pytest.raises(pb.BracketStateError, match="revert_phase"):
        pb.withdraw_participant(t, 2, VOID)


def test_reverting_the_dependent_unblocks_the_withdrawal() -> None:
    t = pb.advance_phase(_play_season(_season_playoffs()), "playoffs")
    t = pb.revert_phase(t, "playoffs")

    t, _ = pb.withdraw_participant(t, 2, VOID)
    assert next(p for p in t.participants if p.id == 2).withdrawn


def test_a_non_qualifier_can_withdraw_with_the_playoffs_live() -> None:
    """The gate blocks being *in* a live phase, not merely withdrawing while one exists.

    The worry this pins off: a forfeit hands opponents free wins, so could it reorder the table
    the playoffs drew from and invalidate a bracket that never held the team? No — the playoffs
    could not be live unless the season were already complete, and a complete season has nothing
    left to forfeit. So the team that finished last can still walk away.
    """
    t = pb.advance_phase(_play_season(_season_playoffs(n=8, cut=4)), "playoffs")
    assert 8 not in _cut_ids(t)

    assert pb.withdrawal_changes_advancement(t, 8) == []
    t, _ = pb.withdraw_participant(t, 8, FORFEIT)
    assert next(p for p in t.participants if p.id == 8).withdrawn
    assert _cut_ids(t) == _cut_ids(pb.advance_phase(_play_season(_season_playoffs()), "playoffs"))


def test_a_preview_is_never_invalidated() -> None:
    """It is built from placeholders, so it holds no real entrant — provisional by construction."""
    t = pb.preview_phase(_season_playoffs(), "playoffs")

    assert pb.withdrawal_changes_advancement(t, 2) == []
    t, _ = pb.withdraw_participant(t, 2, FORFEIT)
    assert next(p for p in t.participants if p.id == 2).withdrawn


def test_the_gate_names_the_phases_and_touches_nothing() -> None:
    t = pb.advance_phase(_play_season(_season_playoffs()), "playoffs")
    before = pb.tournament_to_dict(t)

    assert pb.withdrawal_changes_advancement(t, 2) == ["playoffs"]
    assert pb.tournament_to_dict(t) == before


def test_withdrawing_twice_from_a_tournament_is_refused() -> None:
    t = _season_playoffs()
    t, _ = pb.withdraw_participant(t, 2, VOID)

    with pytest.raises(pb.BracketStateError, match="already withdrawn"):
        pb.withdraw_participant(t, 2, VOID)


def test_withdrawing_a_stranger_from_a_tournament_is_refused() -> None:
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.withdraw_participant(_season_playoffs(), 99, VOID)


def test_the_tournament_records_the_decision_and_the_bracket_records_the_work() -> None:
    """One event per operation call, *per log* — the two logs are at different granularities."""
    t = _season_playoffs()
    t, _ = pb.withdraw_participant(t, 2, FORFEIT, audit=pb.Audit(by="matt", note="folded"))

    assert [e.op for e in t.events][-1:] == ["withdraw_participant"]
    assert t.events[-1].target == 2
    assert t.events[-1].data["policy"] == "forfeit_remaining"
    assert t.events[-1].audit.by == "matt"
    assert [e.op for e in t.phases[0].brackets[0].events][-1:] == ["withdraw"]


def test_a_tournament_withdrawal_is_reinstatable_on_the_phase_bracket() -> None:
    """Because the work was recorded on the bracket it happened to, reinstate finds it there."""
    t = _season_playoffs()
    t, _ = pb.withdraw_participant(t, 2, FORFEIT)

    back, _ = pb.reinstate(t.phases[0].brackets[0], 2)
    assert not pb.get_participant(back, 2).withdrawn


def test_the_tournament_never_invents_a_timestamp() -> None:
    t = _season_playoffs()
    t, _ = pb.withdraw_participant(t, 2, VOID)

    assert all(e.audit.at is None for e in t.events)


def test_expunge_cleans_division_roster_and_reads_still_work() -> None:
    # Struck from the competition means struck from config["divisions"] too: a ghost entry
    # there was a KeyError in division_standings and in phase_results(group=) qualification.
    lg = pb.generate_league(make_participants(6), divisions=2)
    lg2, _ = pb.withdraw(lg, 6, WithdrawalPolicy.EXPUNGE)
    assert 6 not in pb.league_divisions(lg2)[1]
    assert [s.participant_id for s in pb.division_standings(lg2, 1)] == [2, 3]


def test_expunge_reinstate_restores_division_slot_across_a_save() -> None:
    lg = pb.generate_league(make_participants(6), divisions=2)
    before = pb.league_divisions(lg)[1]
    lg2, _ = pb.withdraw(lg, 6, WithdrawalPolicy.EXPUNGE)
    # Reversibility must survive persistence, so round-trip the withdrawn state first.
    lg2 = pb.bracket_from_json(pb.bracket_to_json(lg2))
    lg3, _ = pb.reinstate(lg2, 6)
    assert pb.league_divisions(lg3)[1] == before
    assert [s.participant_id for s in pb.division_standings(lg3, 1)] == [2, 3, 6]


def test_tournament_expunge_leaves_group_results_readable() -> None:
    t = pb.generate_tournament(
        make_participants(6),
        phases=[
            pb.PhaseSpec("season", "league", groups=2),
            pb.PhaseSpec(
                "cut",
                "single_elim",
                entrants=pb.Qualification(sources=pb.top_of_each_group("season", 1)),
            ),
        ],
    )
    t2, _ = pb.withdraw_participant(t, 6, WithdrawalPolicy.EXPUNGE)
    assert [r.participant_id for r in pb.phase_results(t2, "season", group=1)] == [2, 3]


@pytest.mark.parametrize("undo", [False, True])
def test_voiding_leaves_a_semifinal_held_for_an_opponent_choice(undo: bool) -> None:
    # Seed 1 is about to pick which survivor to face, so the other semifinal must wait: starting
    # it would play an opponent who may still be picked. Settling a withdrawal used to open it.
    b = pb.generate_gauntlet(
        make_participants(5), style="dual", opponent_choice=True, choice_scope="round"
    )
    if undo:
        b, _ = pb.withdraw(b, 2, pb.WithdrawalPolicy.VOID_REMAINING)
    first = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, first.id, first.participant2_id)
    held = [m.id for m in b.matches if m.status is pb.MatchStatus.PENDING and 2 in (
        m.participant1_id, m.participant2_id)]
    assert held and any(m.status is pb.MatchStatus.PENDING_CHOICE for m in b.matches)

    if undo:
        b, _ = pb.reinstate(b, 2)
    else:
        b, _ = pb.withdraw(b, first.participant1_id, pb.WithdrawalPolicy.VOID_REMAINING)
    for mid in held:
        m = pb.get_match(b, mid)
        assert m is not None and m.status is pb.MatchStatus.PENDING
