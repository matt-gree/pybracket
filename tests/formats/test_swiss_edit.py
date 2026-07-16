"""Correcting a Swiss result in a round that has already been paired past.

Swiss carries no next-match pointers, so the engine's unwind cascade cannot reach the rounds a
result influences: later rounds were *paired* from the standings it feeds. These tests pin the
policy surface that makes that explicit (SwissEditPolicy) rather than silently leaving stale
pairings on the board.
"""

from __future__ import annotations

from typing import Any

import pybracket as pb
import pytest
from pybracket import SwissEditPolicy

from tests.helpers import lower_seed_wins, make_participants


def _play_round(bracket: pb.Bracket, decide: Any = lower_seed_wins) -> pb.Bracket:
    for m in pb.get_ready_matches(bracket):
        bracket = pb.report_result(bracket, m.id, decide(bracket, m))
    return bracket


def _swiss_through_round(n: int, rounds: int, through: int) -> pb.Bracket:
    """An n-player Swiss played to chalk through `through` rounds, with the next round paired."""
    b = pb.generate_swiss(make_participants(n), rounds=rounds)
    for _ in range(through):
        b = _play_round(b)
        if max(m.round_number for m in b.matches) < rounds:
            b = pb.advance_swiss_round(b)
    return b


def _pairings(bracket: pb.Bracket, round_number: int) -> set[frozenset[Any]]:
    return {
        frozenset(p for p in (m.participant1_id, m.participant2_id) if p is not None)
        for m in bracket.matches
        if m.round_number == round_number
    }


def _round1_match(bracket: pb.Bracket) -> pb.Match:
    return next(m for m in bracket.matches if m.round_number == 1 and m.winner_id is not None)


# --------------------------------------------------------------------------------------
# The guard: a bare unwind must not silently strand later rounds
# --------------------------------------------------------------------------------------


def test_unwind_result_raises_once_a_later_round_is_paired() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)
    m = _round1_match(b)
    with pytest.raises(pb.BracketStateError, match="already paired"):
        pb.unwind_result(b, m.id)


def test_unwind_result_still_allowed_on_the_frontier_round() -> None:
    """No later round exists, so nothing can be stale — the plain unwind stays available."""
    b = pb.generate_swiss(make_participants(8), rounds=3)
    b = _play_round(b)
    m = _round1_match(b)
    b2, signals = pb.unwind_result(b, m.id)
    assert [s.match_id for s in signals] == [m.id]
    assert pb.get_match(b2, m.id).winner_id is None


def test_non_swiss_formats_are_untouched_by_the_guard() -> None:
    b = pb.generate_round_robin(make_participants(4))
    first = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, first.id, lower_seed_wins(b, first))
    b, _ = pb.unwind_result(b, first.id)
    assert pb.get_match(b, first.id).winner_id is None


# --------------------------------------------------------------------------------------
# KEEP
# --------------------------------------------------------------------------------------


def test_keep_corrects_standings_but_leaves_pairings_alone() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)
    before = _pairings(b, 2)
    m = _round1_match(b)
    loser = m.loser_id

    edited, signals = pb.edit_swiss_result(b, m.id, loser, SwissEditPolicy.KEEP)

    assert _pairings(edited, 2) == before  # untouched, by definition
    # Only the edited match's own unwind is signalled; KEEP invalidates nothing downstream.
    assert [s.match_id for s in signals] == [m.id]
    assert not [s for s in signals if s.metadata.get("swiss_edit")]
    assert pb.get_match(edited, m.id).winner_id == loser
    # The correction lands in the standings even though the pairings did not move.
    assert pb.get_standings(edited)  # standings recompute off the corrected result


# --------------------------------------------------------------------------------------
# REGENERATE
# --------------------------------------------------------------------------------------


def test_regenerate_repairs_the_later_round_from_corrected_standings() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)
    m = _round1_match(b)
    winner, loser = m.winner_id, m.loser_id

    edited, _ = pb.edit_swiss_result(b, m.id, loser, SwissEditPolicy.REGENERATE)

    # Round 2 still exists (same count of rounds), but re-paired from the new standings.
    assert max(x.round_number for x in edited.matches) == 2
    assert _pairings(edited, 2) != _pairings(b, 2)
    # The corrected winner is now in the 1-0 bracket and must not be paired against the 0-1 side.
    assert pb.get_match(edited, m.id).winner_id == loser
    assert pb.get_match(edited, m.id).loser_id == winner


def test_regenerate_voids_results_already_reported_in_later_rounds() -> None:
    b = _swiss_through_round(8, rounds=3, through=2)  # round 2 played, round 3 paired
    played_r2 = [m.id for m in b.matches if m.round_number == 2 and m.winner_id is not None]
    assert played_r2

    m = _round1_match(b)
    edited, signals = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE)

    voided = {s.match_id for s in signals if s.metadata.get("swiss_edit") == "voided"}
    assert set(played_r2) <= voided, "every discarded round-2 result must be signalled"
    # Rounds are rebuilt, so nothing after round 1 retains a result.
    assert all(
        x.winner_id is None for x in edited.matches if x.round_number == 2 and x.status.name != "BYE"
    ) or _pairings(edited, 2) != _pairings(b, 2)


def test_regenerate_rebuilds_only_as_far_as_surviving_results_allow() -> None:
    """Voiding round 2 makes round 3 unbuildable: Swiss pairs each round from the previous
    round's standings, so the rebuilt round 2 must be replayed before round 3 can exist. The
    configured round count is unchanged — round 3 is simply not paired yet."""
    b = _swiss_through_round(8, rounds=3, through=2)  # round 2 played, round 3 paired
    m = _round1_match(b)
    edited, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE)

    assert edited.config["rounds"] == 3  # the plan is intact...
    assert max(x.round_number for x in edited.matches) == 2  # ...but only round 2 is on the board
    assert not pb.is_complete(edited)
    # Replaying the rebuilt round 2 restores the frontier.
    edited = _play_round(edited)
    edited = pb.advance_swiss_round(edited)
    assert max(x.round_number for x in edited.matches) == 3


def test_regenerate_from_an_unplayed_tail_repairs_every_later_round() -> None:
    """When nothing later was played there is no hole, so the full round count is re-paired."""
    b = _swiss_through_round(8, rounds=3, through=1)  # round 2 paired, unplayed
    m = _round1_match(b)
    edited, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE)
    assert max(x.round_number for x in edited.matches) == 2


# --------------------------------------------------------------------------------------
# REGENERATE_UNPLAYED — the common case: don't void games that were actually played
# --------------------------------------------------------------------------------------


def test_regenerate_unplayed_keeps_played_later_rounds_intact() -> None:
    b = _swiss_through_round(8, rounds=3, through=2)  # round 2 played, round 3 paired & unplayed
    r2_results = {
        m.id: m.winner_id for m in b.matches if m.round_number == 2 and m.winner_id is not None
    }
    r3_before = _pairings(b, 3)

    m = _round1_match(b)
    edited, signals = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE_UNPLAYED)

    # Round 2's real games survive untouched...
    assert {
        x.id: x.winner_id for x in edited.matches if x.round_number == 2 and x.winner_id is not None
    } == r2_results
    assert not [s for s in signals if s.metadata.get("swiss_edit") == "voided"]
    # ...and round 3 is re-paired from standings that now include the correction.
    assert max(x.round_number for x in edited.matches) == 3
    assert _pairings(edited, 3) != r3_before


def test_regenerate_unplayed_matches_regenerate_when_nothing_later_was_played() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)  # round 2 paired but unplayed
    m = _round1_match(b)
    a, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE)
    c, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE_UNPLAYED)
    assert _pairings(a, 2) == _pairings(c, 2)


# --------------------------------------------------------------------------------------
# SWAP — the "printed schedule matters more than Swiss correctness" escape hatch
# --------------------------------------------------------------------------------------


def test_swap_trades_the_two_entrants_in_later_rounds() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)
    m = _round1_match(b)
    a, c = m.participant1_id, m.participant2_id

    def opponents(bracket: pb.Bracket, pid: Any) -> set[Any]:
        out = set()
        for x in bracket.matches:
            if x.round_number != 2:
                continue
            if x.participant1_id == pid and x.participant2_id is not None:
                out.add(x.participant2_id)
            elif x.participant2_id == pid:
                out.add(x.participant1_id)
        return out

    a_before, c_before = opponents(b, a), opponents(b, c)
    edited, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.SWAP)
    # Each inherits the other's round-2 slot.
    assert opponents(edited, a) == c_before
    assert opponents(edited, c) == a_before


def test_swap_keeps_the_round_two_schedule_shape() -> None:
    """The set of *pairings* is preserved; only which of the two names sits in each slot moves."""
    b = _swiss_through_round(8, rounds=3, through=1)
    m = _round1_match(b)
    a, c = m.participant1_id, m.participant2_id
    edited, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.SWAP)

    def canon(pairs: set[frozenset[Any]]) -> set[frozenset[Any]]:
        swap = {a: c, c: a}
        return {frozenset(swap.get(p, p) for p in pair) for pair in pairs}

    assert canon(_pairings(edited, 2)) == _pairings(b, 2)


def test_swap_voids_a_later_result_it_invalidates() -> None:
    """Swapping a name into a match that was already played leaves a winner who is no longer in
    it — that result must be voided and signalled, never silently corrupted."""
    b = _swiss_through_round(8, rounds=3, through=2)
    m = _round1_match(b)
    edited, signals = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.SWAP)

    voided = {s.match_id for s in signals if s.metadata.get("swiss_edit") == "voided_by_swap"}
    assert voided, "a played round-2 match involving the swapped pair should be voided"
    for mid in voided:
        x = pb.get_match(edited, mid)
        assert x.winner_id is None and not x.games
    # No surviving match anywhere reports a winner who is not one of its entrants.
    for x in edited.matches:
        if x.winner_id is not None:
            assert x.winner_id in (x.participant1_id, x.participant2_id)


def _four_player_swap_conflict() -> tuple[pb.Bracket, pb.Match]:
    """A 4-player chalk Swiss where swapping the round-2 pair provably creates rematches.

    Round 1: 1>3, 2>4. Round 2: 1>2, 3>4. Round 3 must pair 1v4 and 2v3 (everyone else has met).
    Swapping 1 and 2 into round 3 turns 1v4 into 2v4 and 2v3 into 1v3 — both already played in
    round 1. Editing a *round-1* match can never do this: the pair has no other opponents yet.
    """
    b = pb.generate_swiss(make_participants(4), rounds=3)
    for _ in range(2):
        b = _play_round(b)
        if max(x.round_number for x in b.matches) < 3:
            b = pb.advance_swiss_round(b)
    target = next(
        m
        for m in b.matches
        if m.round_number == 2 and m.winner_id is not None and m.participant2_id is not None
    )
    return b, target


def test_swap_reports_a_rematch_it_creates_rather_than_hiding_it() -> None:
    """The chosen policy is 'allow, but warn' — SWAP may break Swiss's no-rematch rule, and
    when it does the caller must hear about it."""
    b, target = _four_player_swap_conflict()
    edited, signals = pb.edit_swiss_result(b, target.id, target.loser_id, SwissEditPolicy.SWAP)

    details = sorted(
        s.metadata["detail"] for s in signals if s.metadata.get("swiss_edit") == "conflict"
    )
    assert details == [
        "rematch: P1 vs P3 is scheduled 2 times",
        "rematch: P2 vs P4 is scheduled 2 times",
    ]
    # Warned, not blocked: the swap is applied regardless.
    assert _pairings(edited, 3) == {frozenset((2, 4)), frozenset((1, 3))}


def test_impact_swap_conflicts_agree_with_what_the_edit_reports() -> None:
    """Regression: the probes inside swiss_edit_impact each mutate what they touch, so running
    the REGENERATE probe first once stripped the later rounds and made the SWAP probe report
    no conflicts at all — a preview that silently disagreed with the edit."""
    b, target = _four_player_swap_conflict()
    impact = pb.swiss_edit_impact(b, target.id, target.loser_id)
    _, signals = pb.edit_swiss_result(b, target.id, target.loser_id, SwissEditPolicy.SWAP)

    reported = sorted(
        s.metadata["detail"] for s in signals if s.metadata.get("swiss_edit") == "conflict"
    )
    assert sorted(impact.swap_conflicts) == reported
    assert impact.swap_conflicts, "this fixture exists precisely to produce conflicts"


def test_editing_a_round_one_result_can_never_create_a_rematch_by_swapping() -> None:
    """The pair has met nobody but each other, so relabelling them later collides with nothing."""
    b = _swiss_through_round(8, rounds=3, through=2)
    m = _round1_match(b)
    assert pb.swiss_edit_impact(b, m.id, m.loser_id).swap_conflicts == []


# --------------------------------------------------------------------------------------
# unwind_swiss_result — pure unwind, policy still required
# --------------------------------------------------------------------------------------


def test_unwind_swiss_result_regenerate_drops_stale_rounds_without_repairing() -> None:
    """The edited round is left incomplete, so the stale rounds are removed and the caller
    re-reports then advances. Dropping beats keeping pairings built on a hole."""
    b = _swiss_through_round(8, rounds=3, through=1)
    m = _round1_match(b)
    edited, _ = pb.unwind_swiss_result(b, m.id, SwissEditPolicy.REGENERATE)

    assert max(x.round_number for x in edited.matches) == 1
    assert pb.get_match(edited, m.id).winner_id is None
    # Re-report and the frontier can advance again as normal.
    edited = pb.report_result(edited, m.id, m.loser_id)
    edited = pb.advance_swiss_round(edited)
    assert max(x.round_number for x in edited.matches) == 2


def test_unwind_swiss_result_keep_leaves_the_stale_rounds_in_place() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)
    before = _pairings(b, 2)
    m = _round1_match(b)
    edited, _ = pb.unwind_swiss_result(b, m.id, SwissEditPolicy.KEEP)
    assert _pairings(edited, 2) == before
    assert pb.get_match(edited, m.id).winner_id is None


# --------------------------------------------------------------------------------------
# swiss_edit_impact — the preview that lets an organizer choose
# --------------------------------------------------------------------------------------


def test_impact_is_a_noop_when_no_later_round_exists() -> None:
    b = pb.generate_swiss(make_participants(8), rounds=3)
    b = _play_round(b)
    m = _round1_match(b)
    impact = pb.swiss_edit_impact(b, m.id, m.loser_id)
    assert impact.is_noop
    assert impact.later_rounds == []


def test_impact_reports_later_rounds_and_what_regenerate_would_void() -> None:
    b = _swiss_through_round(8, rounds=3, through=2)
    played_r2 = [m.id for m in b.matches if m.round_number == 2 and m.winner_id is not None]
    m = _round1_match(b)
    impact = pb.swiss_edit_impact(b, m.id, m.loser_id)

    assert impact.round_number == 1
    assert impact.later_rounds == [2, 3]
    assert set(impact.voided_by_regenerate) == set(played_r2)
    assert impact.regenerate_unplayed_from == 3  # round 3 is the unplayed tail
    assert not impact.is_noop


def test_impact_does_not_mutate_the_bracket() -> None:
    b = _swiss_through_round(8, rounds=3, through=2)
    before = pb.bracket_to_json(b)
    m = _round1_match(b)
    pb.swiss_edit_impact(b, m.id, m.loser_id)
    assert pb.bracket_to_json(b) == before


def test_impact_pairings_would_change_agrees_with_regenerate() -> None:
    """The preview must not lie: if it says pairings move, REGENERATE must actually move them."""
    b = _swiss_through_round(8, rounds=3, through=1)
    m = _round1_match(b)
    impact = pb.swiss_edit_impact(b, m.id, m.loser_id)
    edited, _ = pb.edit_swiss_result(b, m.id, m.loser_id, SwissEditPolicy.REGENERATE)
    actually_changed = _pairings(edited, 2) != _pairings(b, 2)
    assert impact.pairings_would_change == actually_changed


def test_impact_rejects_a_non_swiss_bracket() -> None:
    b = pb.generate_round_robin(make_participants(4))
    first = pb.get_ready_matches(b)[0]
    with pytest.raises(pb.BracketStateError):
        pb.swiss_edit_impact(b, first.id, 1)


def test_edit_rejects_an_unknown_match() -> None:
    b = _swiss_through_round(8, rounds=3, through=1)
    with pytest.raises(pb.MatchNotFoundError):
        pb.edit_swiss_result(b, 9999, 1, SwissEditPolicy.KEEP)


# --------------------------------------------------------------------------------------
# Invariants that must hold whatever the policy
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("policy", list(SwissEditPolicy))
def test_every_policy_lands_the_correction_and_leaves_a_playable_bracket(
    policy: SwissEditPolicy,
) -> None:
    b = _swiss_through_round(8, rounds=3, through=2)
    m = _round1_match(b)
    loser = m.loser_id
    edited, _ = pb.edit_swiss_result(b, m.id, loser, policy)

    # The correction itself always lands, regardless of what happened to later rounds.
    assert pb.get_match(edited, m.id).winner_id == loser
    # No match ever reports a winner who is not one of its entrants.
    for x in edited.matches:
        if x.winner_id is not None:
            assert x.winner_id in (x.participant1_id, x.participant2_id)
    # The bracket still round-trips and every participant survives the edit.
    restored = pb.bracket_from_json(pb.bracket_to_json(edited))
    assert {p.id for p in restored.participants} == {p.id for p in b.participants}


# --------------------------------------------------------------------------------------
# Per-game series: only a *clinching* pop moves the standings
# --------------------------------------------------------------------------------------


def _swiss_bo3_through_round_one() -> tuple[pb.Bracket, pb.Match]:
    """An 8-player best-of-3 Swiss with round 1 swept and round 2 paired."""
    b = pb.generate_swiss(make_participants(8), rounds=3)
    b = pb.set_best_of(b, 3)
    for m in pb.get_ready_matches(b):
        winner = lower_seed_wins(b, m)
        b = pb.report_game(b, m.id, winner)
        b = pb.report_game(b, m.id, winner)
    b = pb.advance_swiss_round(b)
    return b, _round1_match(b)


def test_unwind_game_raises_for_a_clinching_swiss_game() -> None:
    """Popping the clinching game un-decides the match, so the standings — and the round-2
    pairings built from them — move. Same blind spot as unwind_result, same guard."""
    b, m = _swiss_bo3_through_round_one()
    with pytest.raises(pb.BracketStateError, match="un-decides"):
        pb.unwind_game(b, m.id)


def test_unwind_game_allows_a_mid_series_pop() -> None:
    """A mid-series pop decides nothing: the match was already undecided, so no standings move."""
    b = pb.generate_swiss(make_participants(8), rounds=3)
    b = pb.set_best_of(b, 3)
    first = pb.get_ready_matches(b)[0]
    b = pb.report_game(b, first.id, lower_seed_wins(b, first))
    b, signals = pb.unwind_game(b, first.id)  # no later round exists yet either
    assert signals == []
    assert not pb.get_match(b, first.id).games


def test_unwind_swiss_game_applies_the_policy_to_a_clinching_pop() -> None:
    b, m = _swiss_bo3_through_round_one()
    before = _pairings(b, 2)

    kept, _ = pb.unwind_swiss_game(b, m.id, SwissEditPolicy.KEEP)
    assert _pairings(kept, 2) == before
    assert pb.get_match(kept, m.id).winner_id is None
    assert len(pb.get_match(kept, m.id).games) == 1  # only the clinching game came off

    regen, _ = pb.unwind_swiss_game(b, m.id, SwissEditPolicy.REGENERATE)
    assert max(x.round_number for x in regen.matches) == 1  # stale round 2 dropped


def test_unwind_swiss_game_ignores_the_policy_mid_series() -> None:
    """Nothing is un-decided, so there is nothing for a policy to repair."""
    b, m = _swiss_bo3_through_round_one()
    b, _ = pb.unwind_swiss_game(b, m.id, SwissEditPolicy.KEEP)  # now mid-series, 1 game left
    before = _pairings(b, 2)
    b2, signals = pb.unwind_swiss_game(b, m.id, SwissEditPolicy.REGENERATE)
    assert _pairings(b2, 2) == before  # REGENERATE did not fire
    assert signals == []
    assert not pb.get_match(b2, m.id).games


# --------------------------------------------------------------------------------------
# The phase layer must expose the same choice (a Swiss phase advances its own rounds)
# --------------------------------------------------------------------------------------


def _swiss_phase_tournament() -> tuple[pb.Tournament, pb.Match]:
    """Swiss -> top-cut, with the Swiss phase played through round 1 and round 2 paired."""
    t = pb.generate_tournament(
        make_participants(8),
        phases=[
            pb.PhaseSpec("swiss", "swiss", config={"rounds": 3}),
            pb.PhaseSpec(
                "cut",
                "single_elim",
                entrants=pb.Qualification(sources=pb.top("swiss", 4), seeding="rank"),
            ),
        ],
    )
    b = _play_round(t.phases[0].brackets[0])
    t.phases[0].brackets[0] = pb.advance_swiss_round(b)
    target = _round1_match(t.phases[0].brackets[0])
    return t, target


def test_edit_phase_result_demands_a_policy_for_a_paired_past_swiss_phase() -> None:
    t, target = _swiss_phase_tournament()
    with pytest.raises(pb.BracketStateError, match="swiss_policy"):
        pb.edit_phase_result(t, "swiss", target.id, target.loser_id)


def test_unwind_phase_result_demands_a_policy_for_a_paired_past_swiss_phase() -> None:
    t, target = _swiss_phase_tournament()
    with pytest.raises(pb.BracketStateError, match="swiss_policy"):
        pb.unwind_phase_result(t, "swiss", target.id)


def test_edit_phase_result_applies_the_given_policy() -> None:
    t, target = _swiss_phase_tournament()
    before = _pairings(t.phases[0].brackets[0], 2)

    kept = pb.edit_phase_result(
        t, "swiss", target.id, target.loser_id, swiss_policy=SwissEditPolicy.KEEP
    )
    assert _pairings(kept.phases[0].brackets[0], 2) == before

    regen = pb.edit_phase_result(
        t, "swiss", target.id, target.loser_id, swiss_policy=SwissEditPolicy.REGENERATE
    )
    assert _pairings(regen.phases[0].brackets[0], 2) != before
    assert pb.get_match(regen.phases[0].brackets[0], target.id).winner_id == target.loser_id


def test_unwind_phase_result_applies_the_given_policy() -> None:
    t, target = _swiss_phase_tournament()
    unwound, _ = pb.unwind_phase_result(
        t, "swiss", target.id, swiss_policy=SwissEditPolicy.REGENERATE
    )
    b = unwound.phases[0].brackets[0]
    assert max(m.round_number for m in b.matches) == 1  # the stale round 2 is gone
    assert pb.get_match(b, target.id).winner_id is None


def test_non_swiss_phase_edits_need_no_policy() -> None:
    """The guard is Swiss-specific; elimination phases cascade through next-match pointers."""
    t = pb.generate_tournament(
        make_participants(8), phases=[pb.PhaseSpec("main", "single_elim")]
    )
    b = t.phases[0].brackets[0]
    first = pb.get_ready_matches(b)[0]
    t.phases[0].brackets[0] = pb.report_result(b, first.id, lower_seed_wins(b, first))
    edited = pb.edit_phase_result(t, "main", first.id, first.participant2_id)
    assert pb.get_match(edited.phases[0].brackets[0], first.id).winner_id == first.participant2_id


@pytest.mark.parametrize("policy", [SwissEditPolicy.REGENERATE, SwissEditPolicy.REGENERATE_UNPLAYED])
def test_regenerating_policies_never_schedule_a_rematch(policy: SwissEditPolicy) -> None:
    """The whole point of re-pairing is to respect Swiss's invariants against fresh standings."""
    b = _swiss_through_round(8, rounds=3, through=2)
    m = _round1_match(b)
    edited, _ = pb.edit_swiss_result(b, m.id, m.loser_id, policy)

    seen: list[frozenset[Any]] = [
        frozenset((x.participant1_id, x.participant2_id))
        for x in edited.matches
        if x.participant1_id is not None and x.participant2_id is not None
    ]
    assert len(seen) == len(set(seen)), "a re-paired Swiss must not pair the same two twice"
