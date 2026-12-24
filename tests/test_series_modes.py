"""Series beyond plain best-of: play-all-N, planned games, and best-of by stage.

Three requests the old ``set_best_of`` could not express:

- a Triple Play night: one match of nine games between two sides, all nine played;
- a three-mode best-of-3: each game of a series declared in advance (opaque labels);
- "best-of-3 winners final and grand final" in a double elimination, which keyed on round
  number alone and so also changed winners and losers round 1.
"""

from __future__ import annotations

import pybracket as pb
import pytest
from pybracket import BracketSide, MatchStatus, Series

from tests.helpers import make_participants, simulate


def _only(b: pb.Bracket) -> pb.Match:
    return pb.get_ready_matches(b)[0]


# --------------------------------------------------------------------------------------
# Play all N
# --------------------------------------------------------------------------------------


def _triple_play_night() -> pb.Bracket:
    sides = [pb.Participant("A", 1, "Side A"), pb.Participant("B", 2, "Side B")]
    return pb.set_best_of(pb.generate_round_robin(sides), Series(best_of=9, play_all=True))


def test_play_all_keeps_going_past_the_clinch() -> None:
    b = _triple_play_night()
    m = _only(b)
    for _ in range(5):
        b = pb.report_game(b, m.id, "A")
    assert pb.get_match(b, m.id).status is MatchStatus.READY  # 5-0 decides a best-of-9, not this
    for _ in range(4):
        b = pb.report_game(b, m.id, "B")
    done = pb.get_match(b, m.id)
    assert done.status is MatchStatus.COMPLETED
    assert done.winner_id == "A"
    assert done.series_score == (5, 4)
    assert len(done.games) == 9
    pb.check_invariants(b)


def test_play_all_game_stats_accumulate_for_every_game() -> None:
    b = _triple_play_night()
    m = _only(b)
    for i in range(9):
        b = pb.report_game(b, m.id, "A" if i < 6 else "B", stats={"runs": (i, 1)})
    standing = {s.participant_id: s for s in pb.get_standings(b)}
    assert standing["A"].stat_totals["runs"]["for"] == sum(range(9))


def test_play_all_level_series_is_a_draw_only_where_draws_are_on() -> None:
    sides = [pb.Participant("A", 1, "A"), pb.Participant("B", 2, "B")]
    with pytest.raises(pb.ValidationError, match="play_all=True"):
        pb.set_best_of(pb.generate_round_robin(sides), 4)

    drawn = pb.generate_round_robin(sides, points=pb.PointsSystem(draws_allowed=True))
    b = pb.set_best_of(drawn, Series(4, play_all=True))
    m = _only(b)
    for w in ["A", "A", "B", "B"]:
        b = pb.report_game(b, m.id, w)
    assert pb.get_match(b, m.id).advancement_type is pb.AdvancementType.DRAW


def test_play_all_in_an_elimination_bracket_advances_after_the_last_game() -> None:
    b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), Series(3, play_all=True))
    m = _only(b)
    b = pb.report_game(b, m.id, m.participant1_id)
    b = pb.report_game(b, m.id, m.participant1_id)
    assert pb.get_match(b, m.id).status is MatchStatus.READY
    b = pb.report_game(b, m.id, m.participant2_id)
    assert pb.get_match(b, m.id).winner_id == m.participant1_id
    pb.check_invariants(b)


def test_unwinding_a_play_all_game_reopens_the_match() -> None:
    b = _triple_play_night()
    m = _only(b)
    for i in range(9):
        b = pb.report_game(b, m.id, "A" if i % 2 == 0 else "B")
    b, _ = pb.unwind_game(b, m.id)
    reopened = pb.get_match(b, m.id)
    assert reopened.status is MatchStatus.READY
    assert len(reopened.games) == 8
    pb.check_invariants(b)


def test_play_all_survives_a_save() -> None:
    b = _triple_play_night()
    m = _only(b)
    b = pb.report_game(b, m.id, "A")
    again = pb.bracket_from_json(pb.bracket_to_json(b))
    assert again == b
    assert pb.get_match(again, m.id).play_all


# --------------------------------------------------------------------------------------
# Planned games
# --------------------------------------------------------------------------------------


def test_each_game_of_a_series_can_be_declared_in_advance() -> None:
    modes = ("stars_off", "stars_on", "big_balla")
    b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), Series(3, games=modes))
    m = _only(b)
    assert m.game_plan == list(modes)
    b = pb.report_game(b, m.id, m.participant1_id)
    after = pb.get_match(b, m.id)
    assert after.game_plan[len(after.games)] == "stars_on"  # the game to load next
    assert pb.bracket_from_json(pb.bracket_to_json(b)) == b


MODES = ("stars_off", "stars_on", "big_balla")


def _three_modes(n: int = 4) -> pb.Bracket:
    return pb.set_best_of(pb.generate_single_elim(make_participants(n)), Series(3, games=MODES))


def test_modes_can_be_played_in_any_order() -> None:
    b = pb.report_game(_three_modes(), 1, 1, mode="stars_on")
    m = pb.get_match(b, 1)
    assert m.modes_left == ["stars_off", "big_balla"]
    b = pb.report_game(b, 1, 4)  # not said, so it is the next one planned
    b = pb.report_game(b, 1, 1, mode="big_balla")
    m = pb.get_match(b, 1)
    assert m.game_plan == ["stars_on", "stars_off", "big_balla"]  # game i+1 is game_plan[i]
    assert (m.winner_id, m.modes_left) == (1, [])
    assert pb.bracket_from_json(pb.bracket_to_json(b)) == b


def test_a_mode_with_no_game_left_is_refused() -> None:
    b = pb.report_game(_three_modes(), 1, 1, mode="stars_on")
    with pytest.raises(pb.InvalidResultError, match="no 'stars_on' game left.*'stars_off', 'big_balla'"):
        pb.report_game(b, 1, 1, mode="stars_on")
    with pytest.raises(pb.InvalidResultError, match="no planned modes"):
        plain = pb.set_best_of(pb.generate_single_elim(make_participants(4)), 3)
        pb.report_game(plain, 1, 1, mode="stars_on")


def test_unwinding_puts_the_modes_back_as_planned() -> None:
    start = _three_modes()
    b = pb.report_game(start, 1, 1, mode="big_balla")
    b = pb.report_game(b, 1, 4, mode="stars_on")
    b, _ = pb.unwind_game(b, 1)
    assert pb.get_match(b, 1).game_plan == ["big_balla", "stars_off", "stars_on"]
    b, _ = pb.unwind_game(b, 1)
    assert pb.get_match(b, 1) == pb.get_match(start, 1)

    b = pb.report_game(pb.report_game(start, 1, 1, mode="big_balla"), 1, 1, mode="stars_on")
    b, _ = pb.unwind_result(b, 1)
    assert pb.get_match(b, 1) == pb.get_match(start, 1)


def test_a_repeated_mode_is_marked_off_once() -> None:
    b = pb.set_best_of(
        pb.generate_single_elim(make_participants(4)), Series(3, games=("off", "on", "off"))
    )
    b = pb.report_game(b, 1, 1, mode="off")
    assert pb.get_match(b, 1).modes_left == ["on", "off"]


def test_fixing_which_mode_a_game_was() -> None:
    b = pb.report_game(_three_modes(), 1, 1)
    b, _ = pb.edit_game(b, 1, 1, 1, mode="big_balla")
    assert pb.get_match(b, 1).modes_left == ["stars_off", "stars_on"]


def test_later_rounds_can_change_after_modes_were_played_out_of_order() -> None:
    b = pb.report_game(_three_modes(), 1, 1, mode="big_balla")
    b = pb.set_best_of(b, Series(3, games=MODES), side_overrides={("winners", -1): 5})
    assert pb.get_match(b, 1).modes_left == ["stars_off", "stars_on"]
    assert pb.get_match(b, 3).best_of == 5
    with pytest.raises(pb.BracketStateError, match="already begun"):
        pb.set_best_of(b, 5)


def test_a_plan_longer_than_the_series_is_refused() -> None:
    with pytest.raises(pb.ValidationError, match="planned games"):
        pb.set_best_of(pb.generate_single_elim(make_participants(4)), Series(1, games=("a", "b")))


def test_a_plain_best_of_clears_an_old_plan() -> None:
    b = pb.set_best_of(pb.generate_single_elim(make_participants(4)), Series(3, games=("x",)))
    b = pb.set_best_of(b, 3)
    assert all(m.game_plan == [] for m in b.matches)


# --------------------------------------------------------------------------------------
# Best-of by stage
# --------------------------------------------------------------------------------------


def test_grand_final_and_winners_final_only() -> None:
    """The request from the review that could not be expressed: 16-player double elim,
    best-of-3 winners final and grand final, best-of-1 everywhere else."""
    b = pb.generate_double_elim(make_participants(16))
    b = pb.set_best_of(
        b,
        1,
        side_overrides={(BracketSide.WINNERS, -1): 3, (BracketSide.GRAND_FINAL, 1): 3},
    )
    winners_last = max(m.round_number for m in b.matches if m.bracket_side is BracketSide.WINNERS)
    for m in b.matches:
        if m.bracket_side is BracketSide.WINNERS and m.round_number == winners_last or m.bracket_side is BracketSide.GRAND_FINAL and m.round_number == 1:
            assert m.best_of == 3
        else:
            assert m.best_of == 1, (m.bracket_side, m.round_number)


def test_round_override_alone_still_hits_every_side() -> None:
    b = pb.set_best_of(pb.generate_double_elim(make_participants(8)), 1, round_overrides={1: 3})
    assert {m.best_of for m in b.matches if m.round_number == 1} == {3}


def test_side_beats_round_beats_default() -> None:
    b = pb.set_best_of(
        pb.generate_double_elim(make_participants(8)),
        1,
        round_overrides={2: 3},
        side_overrides={("losers", 2): 5},
    )
    for m in b.matches:
        if m.round_number == 2 and m.bracket_side is BracketSide.LOSERS:
            assert m.best_of == 5
        elif m.round_number == 2:
            assert m.best_of == 3


def test_negative_rounds_count_from_the_end_of_that_side() -> None:
    b = pb.generate_double_elim(make_participants(8))
    losers_last = max(m.round_number for m in b.matches if m.bracket_side is BracketSide.LOSERS)
    b = pb.set_best_of(b, 1, side_overrides={(BracketSide.LOSERS, -2): 3})
    assert {m.best_of for m in b.matches if m.bracket_side is BracketSide.LOSERS and m.round_number == losers_last - 1} == {3}


def test_bad_stages_are_refused() -> None:
    b = pb.generate_single_elim(make_participants(8))
    with pytest.raises(pb.ValidationError, match="no losers rounds"):
        pb.set_best_of(b, 1, side_overrides={(BracketSide.LOSERS, 1): 3})
    with pytest.raises(pb.ValidationError, match="No winners round 9"):
        pb.set_best_of(b, 1, side_overrides={(BracketSide.WINNERS, 9): 3})
    with pytest.raises(pb.ValidationError, match="pairs"):
        pb.set_best_of(b, 1, side_overrides={"finals": 3})  # type: ignore[dict-item]


def test_a_started_match_cannot_change_but_others_can() -> None:
    b = pb.generate_double_elim(make_participants(8))
    m = _only(b)
    b = pb.report_result(b, m.id, m.participant1_id)
    with pytest.raises(pb.BracketStateError, match="already begun"):
        pb.set_best_of(b, 3)
    b = pb.set_best_of(b, 1, side_overrides={(BracketSide.GRAND_FINAL, 1): 5})
    assert simulate(b).state is pb.BracketState.COMPLETE


def test_swiss_rounds_paired_later_keep_the_series() -> None:
    """Swiss pairs each round as it comes, so the setting has to outlive the call."""
    b = pb.generate_swiss(make_participants(8), rounds=3)
    b = pb.set_best_of(b, 3, side_overrides={(BracketSide.WINNERS, -1): Series(5, games=("x",))})
    while not pb.is_complete(b):
        ready = pb.get_ready_matches(b)
        if not ready:
            b = pb.advance_swiss_round(b)
            continue
        for m in ready:
            b = pb.report_result(b, m.id, m.participant1_id)
    by_round = {m.round_number: (m.best_of, tuple(m.game_plan)) for m in b.matches if m.participant2_id}
    assert by_round == {1: (3, ()), 2: (3, ()), 3: (5, ("x",))}
    assert pb.bracket_from_json(pb.bracket_to_json(b)) == b
