"""Adversarial edge cases: the corners a TO actually hits, kept green permanently.

Grown out of a review battery that found real bugs (each of those has a regression test in its
topical file); the cases here are the edges that *passed* and must keep passing, plus a seeded
random-walk invariant check across every format.
"""
from __future__ import annotations

import random

import pybracket as pb

from tests.helpers import make_participants, simulate

# --------------------------------------------------------------------------------------
# Tiny and odd fields
# --------------------------------------------------------------------------------------


def test_two_player_double_elim_completes() -> None:
    b = simulate(pb.generate_double_elim(make_participants(2)))
    winner = pb.get_winner(b)
    assert winner is not None and winner.id == 1


def test_three_player_double_elim_with_upsets_completes() -> None:
    b = pb.generate_double_elim(make_participants(3))
    guard = 0
    while not pb.is_complete(b):
        guard += 1
        assert guard < 20
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, m.participant2_id)  # upsets exercise the losers side
    assert pb.get_winner(b) is not None


def test_two_player_round_robin() -> None:
    b = pb.generate_round_robin(make_participants(2))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, 2)
    assert [(s.rank, s.participant_id) for s in pb.get_standings(b)] == [(1, 2), (2, 1)]


def test_odd_field_league_rest_weeks_complete() -> None:
    lg = pb.generate_league(make_participants(5))
    for m in list(lg.matches):
        cur = pb.get_match(lg, m.id)
        lg = pb.report_result(lg, m.id, cur.participant1_id)
    assert pb.is_complete(lg)
    assert len(lg.matches) == 10  # C(5,2): the resting team costs weeks, never games
    assert len(pb.league_schedule(lg)) == 5


# --------------------------------------------------------------------------------------
# Swiss under stress
# --------------------------------------------------------------------------------------


def test_swiss_forced_rematches_still_complete() -> None:
    # 4 players cannot fill 5 rounds without rematches; pairing must degrade, not deadlock.
    b = pb.generate_swiss(make_participants(4), rounds=5)
    b = simulate(b, advance_swiss=True)
    assert pb.is_complete(b)


def test_swiss_bye_rotates_lowest_first_without_repeats() -> None:
    b = pb.generate_swiss(make_participants(5), rounds=4)
    bye_seq: list[int] = []
    for r in range(4):
        byes = [
            m.winner_id
            for m in b.matches
            if m.round_number == r + 1 and m.status is pb.MatchStatus.BYE
        ]
        bye_seq.append(byes[0])
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, m.participant1_id)
        if r < 3:
            b = pb.advance_swiss_round(b)
    assert len(set(bye_seq)) == 4  # nobody sits twice while others haven't sat at all


# --------------------------------------------------------------------------------------
# Grand-final reset lifecycle, including unwind
# --------------------------------------------------------------------------------------


def test_grand_final_reset_report_unwind_rereport() -> None:
    b = pb.generate_double_elim(make_participants(4))
    while True:
        ready = [
            m
            for m in pb.get_ready_matches(b)
            if m.bracket_side is not pb.BracketSide.GRAND_FINAL
        ]
        if not ready:
            break
        for m in ready:
            b = pb.report_result(b, m.id, m.participant1_id)

    gf = next(
        m
        for m in b.matches
        if m.bracket_side is pb.BracketSide.GRAND_FINAL and m.round_number == 1
    )
    reset_id = next(
        m.id
        for m in b.matches
        if m.bracket_side is pb.BracketSide.GRAND_FINAL and m.round_number == 2
    )
    wb_finalist, lb_finalist = gf.participant1_id, gf.participant2_id

    # The losers-bracket finalist takes set one: the reset activates and decides it all.
    b = pb.report_result(b, gf.id, lb_finalist)
    assert pb.get_match(b, reset_id).status is pb.MatchStatus.READY
    b = pb.report_result(b, reset_id, lb_finalist)
    assert pb.get_winner(b).id == lb_finalist

    # Unwind both sets: the reset returns to PENDING, the title is open again.
    b, _ = pb.unwind_result(b, reset_id)
    b, _ = pb.unwind_result(b, gf.id)
    assert pb.get_match(b, reset_id).status is pb.MatchStatus.PENDING
    assert pb.get_winner(b) is None

    # This time the winners-bracket finalist sweeps: the reset is never needed.
    b = pb.report_result(b, gf.id, wb_finalist)
    assert pb.get_match(b, reset_id).status is pb.MatchStatus.NOT_NEEDED
    assert pb.get_winner(b).id == wb_finalist


# --------------------------------------------------------------------------------------
# Series edges
# --------------------------------------------------------------------------------------


def test_withdraw_mid_series_voids_partial_games_with_signal() -> None:
    lg = pb.generate_league(make_participants(4), best_of=3)
    m = next(x for x in lg.matches if 4 in (x.participant1_id, x.participant2_id))
    opp = m.participant1_id if m.participant2_id == 4 else m.participant2_id
    lg = pb.report_game(lg, m.id, 4, stats={"runs": {4: 5, opp: 2}})

    lg, signals = pb.withdraw(lg, 4, pb.WithdrawalPolicy.FORFEIT_REMAINING)
    assert [(s.match_id, s.metadata.get("withdrawal")) for s in signals] == [
        (m.id, "series_voided")
    ]
    settled = pb.get_match(lg, m.id)
    assert settled.advancement_type is pb.AdvancementType.FORFEIT
    assert settled.winner_id == opp and not settled.games


def test_even_best_of_level_series_settles_as_draw() -> None:
    lg = pb.generate_league(
        make_participants(4), best_of=2, points=pb.PointsSystem(3, 1, 0, draws_allowed=True)
    )
    m = lg.matches[0]
    lg = pb.report_game(lg, m.id, m.participant1_id)
    lg = pb.report_game(lg, m.id, m.participant2_id)
    done = pb.get_match(lg, m.id)
    assert done.advancement_type is pb.AdvancementType.DRAW
    assert done.series_score == (1, 1)


# --------------------------------------------------------------------------------------
# Mid-season schedule surgery
# --------------------------------------------------------------------------------------


def test_with_fixtures_appends_after_final_matchweek() -> None:
    lg = pb.generate_league(make_participants(4))
    last = len(pb.league_schedule(lg))
    lg2 = pb.with_fixtures(lg, [[(1, 2), (3, 4)]], from_matchweek=last + 1)
    assert len(pb.league_schedule(lg2)) == last + 1


# --------------------------------------------------------------------------------------
# Random-walk invariants: play every format to completion under a seeded random driver,
# checking after every operation that (a) the payload round-trips losslessly and (b) the
# read-models never crash. Unwind/re-report is folded in where the format permits it.
# --------------------------------------------------------------------------------------


def _check_invariants(b: pb.Bracket) -> None:
    pb.check_invariants(b)
    data = pb.bracket_to_dict(b)
    again = pb.bracket_to_dict(pb.bracket_from_dict(data))
    assert again == data, "serialization round-trip must be lossless"
    assert [e.seq for e in b.events] == list(range(1, len(b.events) + 1))
    pb.get_standings(b)
    if b.format == "league":
        pb.league_schedule(b)
        for d in range(len(b.config.get("divisions") or [])):
            pb.division_standings(b, d)
    if pb.is_complete(b):
        pb.get_placements(b)


def _random_walk(b: pb.Bracket, rng: random.Random, allow_unwind: bool) -> pb.Bracket:
    steps = 0
    while not pb.is_complete(b):
        steps += 1
        assert steps < 300, "random walk did not terminate"
        ready = pb.get_ready_matches(b)
        if not ready:
            assert b.format == "swiss"
            b = pb.advance_swiss_round(b)
            continue
        m = rng.choice(ready)
        winner = rng.choice([m.participant1_id, m.participant2_id])
        b = pb.report_result(
            b, m.id, winner, stats={"runs": (rng.randint(0, 9), rng.randint(0, 9))}
        )
        if allow_unwind and rng.random() < 0.2:
            b, _ = pb.unwind_result(b, m.id)
        _check_invariants(b)
    return b


def test_random_walk_invariants_all_formats() -> None:
    for seed in (7, 21):
        rng = random.Random(seed)
        for build, allow_unwind in [
            (lambda: pb.generate_single_elim(make_participants(8)), True),
            (lambda: pb.generate_double_elim(make_participants(8)), True),
            (lambda: pb.generate_round_robin(make_participants(5)), True),
            (lambda: pb.generate_league(make_participants(6), divisions=2), True),
            # Bare unwinds are (rightly) refused once later Swiss rounds are paired.
            (lambda: pb.generate_swiss(make_participants(8), rounds=3), False),
        ]:
            b = _random_walk(build(), rng, allow_unwind)
            _check_invariants(b)


# --------------------------------------------------------------------------------------
# Lifecycle random walk: the full organizer's season. Results, unwinds, withdrawals under
# every policy (including EXPUNGE and its snapshot), reinstatements, and substitutions
# (fresh newcomers and returning players alike), interleaved at random — the policy
# interactions fuzzed the way plain results are above.
# --------------------------------------------------------------------------------------


def _lifecycle_walk(b: pb.Bracket, rng: random.Random) -> pb.Bracket:
    withdrawn: list[int] = []
    subbed_out: list[int] = []
    next_id = 100  # fresh ids/seeds for substitutes, clear of the generated field's 1..n
    steps = 0
    while not pb.is_complete(b):
        steps += 1
        assert steps < 500, "lifecycle walk did not terminate"
        roll = rng.random()
        active = [p.id for p in b.participants if not p.withdrawn]
        if roll < 0.10 and len(active) > 3:
            pid = rng.choice(active)
            policy = rng.choice(list(pb.WithdrawalPolicy))
            pb.withdrawal_impact(b, pid, policy)  # the preview must never crash
            b, _ = pb.withdraw(b, pid, policy)
            withdrawn.append(pid)
        elif roll < 0.18 and withdrawn:
            pid = withdrawn.pop(rng.randrange(len(withdrawn)))
            b, _ = pb.reinstate(b, pid)
        elif roll < 0.24 and active:
            out = rng.choice(active)
            if subbed_out and rng.random() < 0.3:  # a substituted-out player returns
                back = subbed_out.pop(rng.randrange(len(subbed_out)))
                b, _ = pb.substitute(b, out, pb.get_participant(b, back))
            else:
                next_id += 1
                b, _ = pb.substitute(
                    b, out, pb.Participant(id=next_id, seed=next_id, name=f"Sub {next_id}")
                )
            subbed_out.append(out)
        else:
            ready = pb.get_ready_matches(b)
            if not ready:
                continue  # everything settled by policy; completeness decides on re-entry
            m = rng.choice(ready)
            winner = rng.choice([m.participant1_id, m.participant2_id])
            b = pb.report_result(
                b, m.id, winner, stats={"runs": (rng.randint(0, 9), rng.randint(0, 9))}
            )
            if rng.random() < 0.15:
                b, _ = pb.unwind_result(b, m.id)
        _check_invariants(b)
    return b


def test_lifecycle_walk_league_and_round_robin() -> None:
    for seed in (3, 11, 42):
        rng = random.Random(seed)
        for build in [
            lambda: pb.generate_league(make_participants(6), divisions=2),
            lambda: pb.generate_round_robin(make_participants(6)),
        ]:
            b = _lifecycle_walk(build(), rng)
            _check_invariants(b)


# --------------------------------------------------------------------------------------
# Swiss corrections: complete an event, then apply every edit policy to an early result
# and replay whatever the policy reopened. The impact preview runs first, as a TO would.
# --------------------------------------------------------------------------------------


def test_swiss_edit_every_policy_then_replay() -> None:
    rng = random.Random(7)
    done = _random_walk(pb.generate_swiss(make_participants(8), rounds=3), rng, False)
    first = next(m for m in done.matches if m.round_number == 1 and m.winner_id is not None)
    for policy in pb.SwissEditPolicy:
        pb.swiss_edit_impact(done, first.id, first.loser_id)
        edited, _ = pb.edit_swiss_result(done, first.id, first.loser_id, policy)
        _check_invariants(edited)
        finished = _random_walk(edited, rng, False)
        _check_invariants(finished)
        assert pb.get_match(finished, first.id).winner_id == first.loser_id


# --------------------------------------------------------------------------------------
# The signup window: a DRAFT league reshaped as entrants arrive and scratch, then
# published and played out — one unbroken history across every regenerate.
# --------------------------------------------------------------------------------------


def test_draft_signup_walk_then_full_season() -> None:
    b = pb.generate_league(make_participants(4), state=pb.BracketState.DRAFT)
    for n in (5, 6, 8):  # three more sign up...
        b = pb.with_participants(b, make_participants(n))
        assert b.state is pb.BracketState.DRAFT
        _check_invariants(b)
    b = pb.with_participants(b, make_participants(7))  # ...and one scratches
    b = pb.publish_bracket(b)
    b = _random_walk(b, random.Random(5), allow_unwind=True)
    assert pb.is_complete(b)
    assert [e.op for e in b.events[:6]] == [
        "generate_league",
        "with_participants",
        "with_participants",
        "with_participants",
        "with_participants",
        "publish_bracket",
    ]
