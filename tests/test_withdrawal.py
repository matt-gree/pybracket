"""Participant withdrawal: the flag, the two policies, the preview, and reinstate.

See WITHDRAWAL_DESIGN.md. The headline is that a withdrawn player stops being *scheduled* —
everything else the policy does is materialized into the matches, so standings keep re-deriving
from the board and no ranking code learns a new input.
"""

from __future__ import annotations

from typing import Any

import pybracket as pb
import pytest
from pybracket import Bracket, WithdrawalPolicy

from tests.helpers import lower_seed_wins, make_participants, simulate

FORFEIT = WithdrawalPolicy.FORFEIT_REMAINING
VOID = WithdrawalPolicy.VOID_REMAINING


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


@pytest.mark.parametrize("policy", [FORFEIT, VOID])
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
    ordering would credit the withdrawn side with the opponent's goals in half of them.
    """
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT, stats={"goals": (0, 3)})

    theirs = _matches_of(b, 3)
    assert len({m.participant1_id for m in theirs}) > 1  # they are on both sides of the slot
    for m in theirs:
        assert m.stats["goals"][3] == 0.0
        assert m.stats["goals"][_other(m, 3)] == 3.0


def _other(m: Any, pid: Any) -> Any:
    return m.participant2_id if m.participant1_id == pid else m.participant1_id


def test_a_per_id_stats_dict_is_refused() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.InvalidResultError, match="differs from match to match"):
        pb.withdraw(lg, 3, FORFEIT, stats={"goals": {3: 0, 1: 3}})


def test_voiding_has_nothing_to_attach_stats_to() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.InvalidResultError, match="credits nobody"):
        pb.withdraw(lg, 3, VOID, stats={"goals": (0, 3)})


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


@pytest.mark.parametrize("policy", [FORFEIT, VOID])
def test_reinstating_puts_the_board_back(policy: WithdrawalPolicy) -> None:
    lg = _play_matchweek(pb.generate_league(make_participants(6)))
    b, _ = pb.withdraw(lg, 3, policy)
    back = pb.reinstate(b, 3)

    assert _board(back) == _board(lg)
    assert not pb.get_participant(back, 3).withdrawn


def _board(b: Bracket) -> Any:
    d = pb.bracket_to_dict(b)
    d.pop("events")
    return d


def test_reinstating_leaves_the_withdrawal_in_the_history() -> None:
    """The log is append-only: it records what happened, not what is currently true."""
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    b = pb.reinstate(b, 3)

    assert [e.op for e in b.events][-2:] == ["withdraw", "reinstate"]


def test_a_player_can_withdraw_again_after_being_reinstated() -> None:
    lg = pb.generate_league(make_participants(4))
    b, _ = pb.withdraw(lg, 3, FORFEIT)
    b = pb.reinstate(b, 3)
    b, _ = pb.withdraw(b, 3, VOID)
    b = pb.reinstate(b, 3)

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

    back = pb.reinstate(b, 3)
    assert all(m.status is pb.MatchStatus.READY for m in _matches_of(back, 3))


def test_a_withdrawal_forfeit_is_undone_but_a_real_no_show_is_kept() -> None:
    """The reason reinstate cannot just unwind their forfeits: it would discard a real one."""
    lg = pb.generate_league(make_participants(6))
    no_show = _matches_of(lg, 3)[0]
    lg = pb.report_result(lg, no_show.id, _other(no_show, 3), pb.AdvancementType.FORFEIT)

    b, _ = pb.withdraw(lg, 3, FORFEIT)
    back = pb.reinstate(b, 3)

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


def test_reinstating_into_paired_swiss_rounds_is_refused() -> None:
    """Handing the forfeit win back moves the standings later rounds were paired from, and no
    pointer links back to them — the SwissEditPolicy problem, not a new one."""
    b = _swiss_through_round(through=1)
    b, _ = pb.withdraw(b, 3, FORFEIT)
    b = _play_ready(b)
    b = pb.advance_swiss_round(b)

    with pytest.raises(pb.BracketStateError, match="SwissEditPolicy"):
        pb.reinstate(b, 3)


def test_reinstating_a_swiss_withdrawal_before_the_next_pairing_works() -> None:
    b = _swiss_through_round(through=1)
    b, _ = pb.withdraw(b, 3, FORFEIT)
    back = pb.reinstate(b, 3)

    assert not pb.get_participant(back, 3).withdrawn
    assert 3 in _paired_ids(back, 2)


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


def test_the_flag_survives_a_phase_boundary() -> None:
    """The other rebuild site, and the easier one to miss.

    Building a phase reseeds its entrants 1..N, constructing each Participant field by field — so
    a field nobody remembered to name is silently dropped on the way into the next bracket. That
    is the kind of thing that passes review and fails in a season, so it is pinned here even
    though tournament-level withdrawal is not built yet.
    """
    t = pb.generate_tournament(
        make_participants(8),
        phases=[
            pb.PhaseSpec("pools", "round_robin", groups=2),
            pb.PhaseSpec(
                "cut",
                "single_elim",
                entrants=pb.Qualification(sources=pb.top_of_each_group("pools", 2)),
            ),
        ],
    )
    for i, bracket in enumerate(t.phases[0].brackets):
        t.phases[0].brackets[i] = simulate(bracket)
    next(p for p in t.participants if p.id == 1).withdrawn = True

    t = pb.draft_phase(t, "cut")

    assert pb.get_participant(t.phases[1].brackets[0], 1).withdrawn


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
    b = pb.reinstate(b, 3)

    assert all(e.audit.at is None for e in b.events)
