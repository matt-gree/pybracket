"""``check_invariants``: what a corrupt bracket looks like, and random play that never makes one.

The first half corrupts valid brackets by hand, one rule at a time, and checks each is caught.
The second half is the property suite: random command sequences on every format, where after
every step the new bracket passes the check and the input bracket is exactly as it was.
"""

from __future__ import annotations

import copy
import random
from collections.abc import Callable
from typing import Any

import pybracket as pb
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pybracket import Bracket, MatchStatus

from tests.helpers import make_participants, simulate


def _half_played(b: Bracket, n: int = 3) -> Bracket:
    for _ in range(n):
        ready = pb.get_ready_matches(b)
        if not ready:
            break
        b = pb.report_result(b, ready[0].id, ready[0].participant1_id)
    return b


def _violations(b: Bracket) -> str:
    return " | ".join(pb.bracket_violations(b))


def test_valid_brackets_pass() -> None:
    for b in [
        pb.generate_single_elim(make_participants(7)),
        pb.generate_double_elim(make_participants(6)),
        simulate(pb.generate_double_elim(make_participants(8))),
        simulate(pb.generate_swiss(make_participants(7), rounds=3), advance_swiss=True),
        simulate(pb.generate_league(make_participants(7), divisions=2)),
        pb.generate_gauntlet(make_participants(5), "dual", opponent_choice=True),
    ]:
        pb.check_invariants(b)


def test_the_error_lists_every_problem() -> None:
    b = _half_played(pb.generate_single_elim(make_participants(8)))
    b.matches[0].winner_id = None
    b.state = pb.BracketState.COMPLETE
    with pytest.raises(pb.InvariantError) as err:
        pb.check_invariants(b)
    assert len(err.value.problems) >= 2
    assert isinstance(err.value, pb.PybracketError)


def test_a_winner_who_never_arrived() -> None:
    b = _half_played(pb.generate_single_elim(make_participants(8)))
    done = next(m for m in b.matches if m.status is MatchStatus.COMPLETED)
    target = pb.get_match(b, done.next_winner_match_id)
    target.participant1_id = None if target.participant1_id == done.winner_id else target.participant1_id
    target.participant2_id = None if target.participant2_id == done.winner_id else target.participant2_id
    assert "never reached" in _violations(b)


def test_a_player_left_behind_by_an_unwind() -> None:
    """The bug class the copy cannot catch: a slot still filled after its source was cleared."""
    b = _half_played(pb.generate_single_elim(make_participants(8)), 2)
    done = next(m for m in b.matches if m.status is MatchStatus.COMPLETED)
    done.winner_id = done.loser_id = done.advancement_type = None
    done.status = MatchStatus.READY
    assert "no settled feeder delivered" in _violations(b)


def test_status_and_result_disagree() -> None:
    b = pb.generate_round_robin(make_participants(4))
    b.matches[0].status = MatchStatus.COMPLETED
    assert "advancement_type" in _violations(b)

    b = pb.generate_round_robin(make_participants(4))
    b.matches[0].participant2_id = None
    assert "READY with an empty slot" in _violations(b)

    b = pb.generate_round_robin(make_participants(4))
    b.matches[0].winner_id = 1
    assert "carries a result" in _violations(b)


def test_unknown_and_duplicate_ids() -> None:
    b = pb.generate_round_robin(make_participants(4))
    b.matches[0].participant1_id = 99
    assert "not a participant" in _violations(b)

    b = pb.generate_round_robin(make_participants(4))
    b.matches[1].id = b.matches[0].id
    assert "Duplicate match ids" in _violations(b)

    b = pb.generate_round_robin(make_participants(4))
    b.rounds[0].match_ids.append(12345)
    assert "missing match" in _violations(b)


def test_someone_scheduled_twice_in_a_round() -> None:
    b = pb.generate_round_robin(make_participants(4))
    first = [m for m in b.matches if m.round_number == 1]
    first[1].participant1_id = first[0].participant1_id
    assert "plays twice" in _violations(b)


def test_a_decided_series_left_open() -> None:
    b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), 3)
    m = pb.get_ready_matches(b)[0]
    b = pb.report_game(b, m.id, m.participant1_id)
    b.matches[[x.id for x in b.matches].index(m.id)].games.append(
        pb.Game(2, m.participant1_id, m.participant2_id)
    )
    assert "series is decided" in _violations(b)


def test_state_disagrees_with_the_board() -> None:
    b = simulate(pb.generate_single_elim(make_participants(4)))
    b.state = pb.BracketState.PUBLISHED
    assert "not COMPLETE" in _violations(b)


def test_division_rosters_must_match_the_field() -> None:
    b = pb.generate_league(make_participants(6), divisions=2)
    b.config["divisions"][0].append(99)
    assert "division rosters" in _violations(b)


def test_history_must_rise_within_seq() -> None:
    b = _half_played(pb.generate_single_elim(make_participants(4)), 1)
    b.events[0], b.events[1] = b.events[1], b.events[0]
    assert "History sequence" in _violations(b)
    b = _half_played(pb.generate_single_elim(make_participants(4)), 1)
    b.seq -= 1
    assert "History sequence" in _violations(b)


def test_a_partial_history_is_valid() -> None:
    # A board saved without its history, then loaded with only some entries (or none), is fine.
    b = _half_played(pb.generate_single_elim(make_participants(4)), 1)
    b.events.pop(0)
    assert _violations(b) == ""
    b.events = []
    assert _violations(b) == ""


# --------------------------------------------------------------------------------------
# Property suite: random commands on every format.
# --------------------------------------------------------------------------------------

_DRAWS = pb.PointsSystem(draws_allowed=True)

_TABLES = ("round_robin", "league", "swiss")

BUILDERS: dict[str, Callable[[int], Bracket]] = {
    "single_elim": lambda n: pb.generate_single_elim(make_participants(n), third_place_match=n >= 4),
    "double_elim": lambda n: pb.generate_double_elim(make_participants(n)),
    "double_elim_no_reset": lambda n: pb.generate_double_elim(
        make_participants(n), grand_final_reset=False
    ),
    "round_robin": lambda n: pb.generate_round_robin(make_participants(n), points=_DRAWS),
    "league": lambda n: pb.generate_league(
        make_participants(max(n, 4)), divisions=2, points=_DRAWS
    ),
    "swiss": lambda n: pb.generate_swiss(make_participants(n), rounds=3),
    "gauntlet": lambda n: pb.generate_gauntlet(make_participants(n), "single"),
}


def _snapshot(b: Bracket) -> Any:
    return pb.bracket_to_dict(b)


def _step(b: Bracket, rng: random.Random) -> Bracket:
    """One random command. Refusals (PybracketError) are fine; corrupt results are not."""
    ready = pb.get_ready_matches(b)
    played = [m for m in b.matches if m.status is MatchStatus.COMPLETED]
    roll = rng.random()
    if "ended" in b.config and roll < 0.4:
        return pb.resume_bracket(b)
    if roll > 0.97:
        name = rng.choice([None, *(p.id for p in b.participants)])
        if b.format not in _TABLES:
            return pb.end_bracket(b, name)
        return pb.end_bracket(
            b, settle=rng.choice(list(pb.SettlePolicy)),
            no_shows=rng.choice([None, [], [rng.choice(b.participants).id]]),
        )
    roll = rng.random()
    if roll < 0.08 and (under_way := [m for m in ready if m.games]):
        m = rng.choice(under_way)
        return pb.end_series(
            b, m.id, rng.choice([None, m.participant1_id, m.participant2_id]),
            advancement_type=rng.choice(["result", "forfeit"]),
        )
    if roll < 0.08 and (logged := [m for m in played if m.games]):
        return pb.resume_series(b, rng.choice(logged).id)[0]
    roll = rng.random()
    if roll < 0.06 and ready:
        return pb.report_double_forfeit(b, rng.choice(ready).id)
    if roll < 0.12 and b.format in _TABLES and pb.is_complete(b):
        level: dict[int, list[int]] = {}
        for s in pb.get_standings(b):
            level.setdefault(s.rank, []).append(s.participant_id)
        return pb.play_tiebreak(b, rng.choice(list(level.values())), best_of=rng.choice([1, 3]))
    if roll < 0.13 and b.format in _TABLES:
        return pb.cancel_tiebreak(b)
    if roll < 0.16 and (gone := [p.id for p in b.participants if p.withdrawn]):
        return pb.reinstate(b, rng.choice(gone))[0]
    roll = rng.random()
    if b.format == "swiss" and not ready and not pb.is_complete(b):
        return pb.advance_swiss_round(b)
    if ready and roll < 0.45:
        m = rng.choice(ready)
        winner = rng.choice([m.participant1_id, m.participant2_id])
        return pb.report_result(b, m.id, winner, stats={"runs": (rng.randint(0, 9), 1)})
    if ready and roll < 0.65:
        m = rng.choice(ready)
        mode = rng.choice([None, *m.modes_left])
        return pb.report_game(
            b, m.id, rng.choice([m.participant1_id, m.participant2_id]), mode=mode
        )
    if ready and roll < 0.70:
        return pb.report_draw(b, rng.choice(ready).id)
    if roll < 0.80 and (logged := [m for m in b.matches if m.games]):
        m = rng.choice(logged)
        winner = rng.choice([m.participant1_id, m.participant2_id])
        mode = rng.choice([None, *m.modes_left])
        return pb.edit_game(b, m.id, rng.randint(1, len(m.games)), winner, mode=mode)[0]
    if played and roll < 0.80:
        m = rng.choice(played)
        winner = rng.choice([m.participant1_id, m.participant2_id, None])
        kind = None if winner else rng.choice([None, "double_forfeit"])
        return pb.edit_result(b, m.id, winner, kind, metadata={"fixed": True})[0]
    if played and roll < 0.87:
        return pb.unwind_result(b, rng.choice(played).id)[0]
    if roll < 0.92:
        with_games = [m for m in b.matches if m.games]
        if with_games:
            return pb.unwind_game(b, rng.choice(with_games).id)[0]
    active = [p.id for p in b.participants if not p.withdrawn]
    if roll < 0.96 and len(active) > 3:
        policy = rng.choice(list(pb.WithdrawalPolicy))
        return pb.withdraw(b, rng.choice(active), policy)[0]
    if b.format != "gauntlet" and len(b.participants) < 12:
        fresh = max(p.id for p in b.participants) + 1
        return pb.add_participant(b, pb.Participant(fresh, fresh, f"Late {fresh}"))
    return b


@settings(max_examples=60, deadline=None)
@given(
    fmt=st.sampled_from(sorted(BUILDERS)),
    n=st.integers(min_value=3, max_value=9),
    seed=st.integers(min_value=0, max_value=2**32 - 1),
    series=st.sampled_from([
        None, pb.Series(3), pb.Series(3, play_all=True), pb.Series(3, games=("a", "b", "c")),
        pb.Series(5, games=("a", "a", "b")), pb.Series(2, play_all=True, games=("a", "b")),
    ]),
)
def test_random_commands_keep_every_invariant(
    fmt: str, n: int, seed: int, series: pb.Series | None
) -> None:
    rng = random.Random(seed)
    b = BUILDERS[fmt](n)
    if series is not None:
        b = pb.set_best_of(b, series)
    pb.check_invariants(b)
    table = {row.match_id: row for row in pb.match_rows(b)}
    for _ in range(40):
        before = _snapshot(b)
        kept = copy.deepcopy(b)
        try:
            new = _step(b, rng)
        except pb.PybracketError:
            new = b
        # The input is never changed, whether the op succeeded or refused.
        assert _snapshot(b) == before
        assert b == kept
        pb.check_invariants(new)
        # One public operation call is one history entry, so seq moves by exactly one (or not at
        # all on a refusal), and bracket_changes hands back exactly that entry.
        assert new.seq == b.seq + (new is not b)
        ch = pb.bracket_changes(b, new)
        assert [e.seq for e in ch.events] == ([new.seq] if new is not b else [])
        # Writing only the changed rows leaves the same table as rebuilding all of it.
        for mid in ch.matches_removed:
            del table[mid]
        moved = None if ch.rounds_changed else ch.matches_added + ch.matches_changed
        for row in pb.match_rows(new, moved):
            table[row.match_id] = row
        assert table == {row.match_id: row for row in pb.match_rows(new)}
        # However the modes were played, dropped and swapped, a match keeps the set it was given.
        for m in new.matches:
            planned = series.games if series and m.tiebreak_set is None else ()
            assert sorted(m.game_plan) == sorted(planned)
        b = new


@settings(max_examples=60, deadline=None)
@given(
    fmt=st.sampled_from(sorted(BUILDERS)),
    n=st.integers(min_value=3, max_value=9),
    seed=st.integers(min_value=0, max_value=2**32 - 1),
)
def test_ending_and_resuming_restores_the_board(fmt: str, n: int, seed: int) -> None:
    """From any point in play, and again with a series in progress."""
    rng = random.Random(seed)
    b = pb.set_best_of(BUILDERS[fmt](n), 3)
    strip = lambda b: {  # noqa: E731
        k: v for k, v in _snapshot(b).items() if k not in ("events", "seq")
    }
    for _ in range(rng.randint(0, 30)):
        try:
            b = _step(b, rng)
        except pb.PybracketError:
            continue
        if "ended" in b.config:
            b = pb.resume_bracket(b)
    if pb.is_complete(b):
        return
    ended = pb.end_bracket(b) if b.format not in _TABLES else (
        pb.end_bracket(b, settle=rng.choice(list(pb.SettlePolicy)))
    )
    pb.check_invariants(ended)
    assert pb.is_complete(ended) and pb.get_ready_matches(ended) == []
    again = pb.bracket_from_json(pb.bracket_to_json(ended))
    assert again == ended
    placed = [p.participant_id for p in pb.get_placements(ended)]
    assert len(placed) == len(set(placed)) == len(b.participants)  # everyone, once
    assert [p.position for p in pb.get_placements(ended)][0] == 1
    assert strip(pb.resume_bracket(again)) == strip(b)


@settings(max_examples=40, deadline=None)
@given(
    fmt=st.sampled_from(["single_elim", "double_elim", "round_robin", "league", "gauntlet"]),
    n=st.integers(min_value=3, max_value=9),
    seed=st.integers(min_value=0, max_value=2**32 - 1),
)
def test_report_then_unwind_restores_the_board(fmt: str, n: int, seed: int) -> None:
    """Undoing the last result puts every match back as it was (only the history grows)."""
    rng = random.Random(seed)
    b = BUILDERS[fmt](n)
    for _ in range(rng.randint(0, 6)):
        ready = pb.get_ready_matches(b)
        if not ready:
            break
        m = rng.choice(ready)
        b = pb.report_result(b, m.id, rng.choice([m.participant1_id, m.participant2_id]))
    ready = pb.get_ready_matches(b)
    if not ready:
        return
    m = rng.choice(ready)
    after, _ = pb.unwind_result(
        pb.report_result(b, m.id, rng.choice([m.participant1_id, m.participant2_id])), m.id
    )
    strip = lambda d: {k: v for k, v in d.items() if k not in ("events", "seq")}  # noqa: E731
    assert strip(_snapshot(after)) == strip(_snapshot(b))
