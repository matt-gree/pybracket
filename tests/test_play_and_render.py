"""The parts for people and agents: ``players``, ``play_out``, ``render`` and helpful errors."""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from typing import Any

import pybracket as pb
import pytest

from tests.helpers import make_participants

NAMES = ["Mario", "Luigi", "Peach", "Daisy", "Yoshi", "Birdo", "Wario", "Waluigi", "DK"]
POINTS = pb.PointsSystem(win=3, draw=1, loss=0)

MAKERS: dict[str, Callable[[int], pb.Bracket]] = {
    "single": lambda n: pb.generate_single_elim(make_participants(n)),
    "third": lambda n: pb.generate_single_elim(make_participants(n), third_place_match=n > 3),
    "double": lambda n: pb.generate_double_elim(make_participants(n)),
    "padded": lambda n: pb.generate_double_elim(make_participants(n), compact=False),
    "robin": lambda n: pb.generate_round_robin(make_participants(n), points=POINTS),
    "swiss": lambda n: pb.generate_swiss(make_participants(n), rounds=min(3, n - 1)),
    "ladder": lambda n: pb.generate_gauntlet(make_participants(n), style="single"),
    "dual": lambda n: pb.generate_gauntlet(make_participants(n), "dual", opponent_choice=True),
    "league": lambda n: pb.generate_league(make_participants(n), divisions=2 if n > 3 else 1),
}


def _by_hand(b: pb.Bracket, pick: Callable[[Any, Any], Any]) -> pb.Bracket:
    """What a caller would write without play_out, using only public operations."""
    while not pb.is_complete(b):
        if ready := pb.get_ready_matches(b):
            for m in ready:
                if pb.get_match(b, m.id).status is not pb.MatchStatus.READY:
                    continue
                pair = [pb.get_participant(b, i) for i in (m.participant1_id, m.participant2_id)]
                won = pick(*pair)
                b = pb.report_draw(b, m.id) if won is None else pb.report_result(b, m.id, won.id)
            continue
        choice = [m for m in b.matches if m.status is pb.MatchStatus.PENDING_CHOICE]
        if choice:
            b = pb.report_choice(b, choice[0].id, max(choice[0].metadata["choice_pool"]))
        else:
            b = pb.advance_swiss_round(b)
    return b


class TestPlayOut:
    @pytest.mark.parametrize("n", [2, 3, 5, 8, 11])
    @pytest.mark.parametrize("name", MAKERS)
    def test_same_bracket_and_history_as_reporting_each_match(self, name: str, n: int) -> None:
        b, before = MAKERS[name](n), pb.bracket_to_dict(MAKERS[name](n))
        for seed in range(4):
            a, c = random.Random(seed), random.Random(seed)
            played = pb.play_out(b, lambda x, y, r=a: r.choice((x, y)))
            assert played == _by_hand(b, lambda x, y, r=c: r.choice((x, y)))
            pb.check_invariants(played)
            assert pb.is_complete(played)
        assert pb.bracket_to_dict(b) == before

    def test_the_better_seed_wins_by_default(self) -> None:
        winner = pb.get_winner(pb.play_out(pb.generate_double_elim(pb.players(NAMES))))
        assert winner is not None and winner.name == "Mario"

    def test_none_is_a_draw(self) -> None:
        rr = pb.play_out(MAKERS["robin"](4), lambda a, b: None)
        assert {s.draws for s in pb.get_standings(rr)} == {3}
        with pytest.raises(pb.InvalidResultError, match="Draws are not enabled"):
            pb.play_out(MAKERS["single"](4), lambda a, b: None)

    def test_a_series_under_way_goes_on_from_its_score(self) -> None:
        b = pb.set_best_of(MAKERS["single"](4), 5)
        b = pb.report_game(b, 1, 4)
        b = pb.play_out(b)
        assert pb.get_match(b, 1).series_score == (3, 1)
        pb.check_invariants(b)

    def test_a_draft_is_refused(self) -> None:
        with pytest.raises(pb.BracketStateError, match="publish"):
            pb.play_out(pb.generate("swiss", make_participants(4), state="draft"))


class TestRender:
    def test_a_bracket_part_way_through(self) -> None:
        b = pb.generate_single_elim(pb.players(NAMES[:4]))
        b = pb.report_result(b, 1, 1)
        assert pb.render(b) == """\
single elim · 4 players · published · 1 played

Semifinals  Final
Mario ┐
      ├─#1  Mario ┐
Daisy ┘           │
                  ├─#3
Luigi ┐           │
      ├─#2  ──────┘
Peach ┘

Ready: #2 Luigi vs Peach"""

    @pytest.mark.parametrize("n", [2, 3, 5, 6, 7, 8, 9, 13, 16, 24])
    @pytest.mark.parametrize("name", MAKERS)
    def test_every_shape_shows_every_player_at_every_stage(self, name: str, n: int) -> None:
        start, r = MAKERS[name](n), random.Random(n)
        mid = start
        for m in pb.get_ready_matches(start)[::2]:
            mid = pb.report_result(mid, m.id, r.choice((m.participant1_id, m.participant2_id)))
        end = pb.play_out(mid, lambda a, b: r.choice((a, b)))
        for b in (start, mid, end):
            text = pb.render(b)
            words = text.replace(",", " ").split()
            assert all(p.name in words for p in b.participants)
            assert not any(line.endswith(" ") for line in text.splitlines())
            if b.format in ("single_elim", "double_elim", "gauntlet"):
                shown = {int(i) for i in re.findall(r"#(\d+)", text)}
                hidden = {
                    m.id
                    for m in b.matches
                    if m.is_grand_final_reset and m.participant1_id is None
                }
                assert {m.id for m in b.matches} - hidden <= shown
        assert "Winner: " in pb.render(end)

    def test_print_and_repr(self) -> None:
        b = pb.generate_double_elim(make_participants(4))
        assert str(b) == pb.render(b)
        assert repr(b) == "<Bracket double_elim: 4 participants, 0 of 7 matches played, published>"
        assert repr(b.matches[0]) == "<Match 1: winners round 1, 1 vs 4, ready>"
        won = pb.report_result(b, 1, 4)
        assert repr(won.matches[0]) == "<Match 1: winners round 1, 4 beat 1, completed>"

    def test_tournament(self) -> None:
        t = pb.generate_tournament(pb.players(NAMES[:8]), [
            pb.PhaseSpec("pools", "round_robin", groups=2),
            pb.PhaseSpec("cut", "single_elim",
                         entrants=pb.Qualification(pb.top_of_each_group("pools", 2))),
        ])
        text = str(t)
        assert "== pools ==" in text and "-- group 1 --" in text and "not drafted yet" in text


class TestErrorsSayWhatToDo:
    def test_names_instead_of_participants(self) -> None:
        with pytest.raises(pb.ValidationError, match=r"'Mario'.*players\(\[\.\.\.\]\)"):
            pb.generate_single_elim(NAMES)  # type: ignore[arg-type]

    def test_the_wrong_winner(self) -> None:
        with pytest.raises(pb.InvalidResultError, match="match 1, which is 1 vs 8"):
            pb.report_result(MAKERS["single"](8), 1, 2)

    def test_a_match_that_is_not_ready(self) -> None:
        with pytest.raises(pb.BracketStateError, match="waiting on match 5 and match 6"):
            pb.report_result(MAKERS["single"](8), 7, 1)

    def test_a_match_that_does_not_exist(self) -> None:
        with pytest.raises(pb.MatchNotFoundError, match="Ready to play now: 1, 2, 3, 4"):
            pb.report_result(MAKERS["single"](8), 99, 1)

    def test_a_phase_that_does_not_exist(self) -> None:
        t = pb.generate_tournament(make_participants(4), [pb.PhaseSpec("pools", "round_robin")])
        with pytest.raises(pb.ValidationError, match="this tournament has 'pools'"):
            pb.phase_results(t, "pool")


def test_an_opponent_choice_is_in_the_history() -> None:
    """``seq`` is what a caller locks on, so every change to the board has to move it."""
    b = MAKERS["dual"](6)
    chooser = next(m for m in b.matches if m.status is pb.MatchStatus.PENDING_CHOICE)
    opponent = chooser.metadata["choice_pool"][1]
    after = pb.report_choice(b, chooser.id, opponent, audit=pb.Audit(by="matt"))
    assert after.seq == b.seq + 1
    event = after.events[-1]
    assert (event.op, event.target, event.data) == (
        "report_choice", chooser.id, {"opponent_id": opponent})
    assert event.audit.by == "matt"
