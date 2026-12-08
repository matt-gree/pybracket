"""add_participant for round robins and leagues: the late entrant's fixtures, slotted in place."""

from __future__ import annotations

from collections import Counter

import pybracket as pb
import pytest
from pybracket import CrossDivision, Participant

from tests.helpers import make_participants, simulate


def _late(pid: int = 99) -> Participant:
    return Participant(id=pid, seed=pid, name=f"Late {pid}")


def _play_round(b: pb.Bracket, number: int) -> pb.Bracket:
    for m in [m for m in pb.get_ready_matches(b) if m.round_number == number]:
        b = pb.report_result(b, m.id, m.participant1_id)
    return b


def _opponents(b: pb.Bracket, pid: int) -> Counter[int]:
    return Counter(
        m.participant2_id if m.participant1_id == pid else m.participant1_id
        for m in b.matches
        if pid in (m.participant1_id, m.participant2_id)
    )


def test_round_robin_entrant_plays_everyone_once() -> None:
    b = _play_round(pb.generate_round_robin(make_participants(6)), 1)
    late = pb.add_participant(b, _late())
    assert _opponents(late, 99) == Counter(dict.fromkeys(range(1, 7), 1))
    pb.check_invariants(late)
    assert simulate(late).state is pb.BracketState.COMPLETE


def test_an_odd_field_fills_the_rest_slots_first() -> None:
    """Five players: everyone rests once. The newcomer takes those rests, no rounds added,
    except where the resting round has already been played."""
    b = pb.generate_round_robin(make_participants(5))
    rounds_before = len(b.rounds)
    late = pb.add_participant(b, _late())
    assert len(late.rounds) == rounds_before
    for r in late.rounds:
        players = [x for mid in r.match_ids for m in [pb.get_match(late, mid)]
                   for x in (m.participant1_id, m.participant2_id)]
        assert len(players) == len(set(players)) == 6


def test_played_rounds_are_never_used() -> None:
    b = _play_round(pb.generate_round_robin(make_participants(5)), 1)
    late = pb.add_participant(b, _late())
    round_one = [pb.get_match(late, mid) for mid in late.rounds[0].match_ids]
    assert 99 not in {x for m in round_one for x in (m.participant1_id, m.participant2_id)}
    assert len(late.rounds) == len(b.rounds) + 1  # the round-1 rest's game went to the end


def test_nothing_already_scheduled_moves() -> None:
    b = _play_round(pb.generate_round_robin(make_participants(6)), 1)
    late = pb.add_participant(b, _late())
    before = {m.id: (m.round_number, m.participant1_id, m.participant2_id, m.winner_id)
              for m in b.matches}
    after = {m.id: (m.round_number, m.participant1_id, m.participant2_id, m.winner_id)
             for m in late.matches if m.id in before}
    assert after == before


def test_round_names_follow_the_new_last_round() -> None:
    b = pb.generate_round_robin(make_participants(4))
    late = pb.add_participant(b, _late())
    assert late.rounds[-1].name == "Final Round"
    assert sum(r.name == "Final Round" for r in late.rounds) == 1


def test_round_robin_twice_meets_everyone_twice() -> None:
    b = pb.generate_round_robin(make_participants(4), times=2)
    late = pb.add_participant(b, _late())
    assert _opponents(late, 99) == Counter(dict.fromkeys(range(1, 5), 2))


def test_withdrawn_players_are_skipped() -> None:
    b = _play_round(pb.generate_round_robin(make_participants(6)), 1)
    b, _ = pb.withdraw(b, 3, pb.WithdrawalPolicy.FORFEIT_REMAINING)
    late = pb.add_participant(b, _late())
    assert 3 not in _opponents(late, 99)
    pb.check_invariants(late)


def test_league_entrant_joins_the_smallest_division() -> None:
    b = _play_round(pb.generate_league(make_participants(7), divisions=2), 1)
    late = pb.add_participant(b, _late())
    rosters = pb.league_divisions(late)
    joined = next(d for d, r in enumerate(rosters) if 99 in r)
    assert len(rosters[joined]) == 4
    assert set(_opponents(late, 99)) == set(rosters[joined]) - {99}
    assert all(
        m.metadata["division"] == joined
        for m in late.matches if 99 in (m.participant1_id, m.participant2_id)
    )
    assert late.events[-1].data == {"matches": late.events[-1].data["matches"], "division": joined}
    pb.check_invariants(late)
    pb.division_standings(simulate(late), joined)


def test_league_division_can_be_chosen() -> None:
    b = pb.generate_league(make_participants(6), divisions=2)
    late = pb.add_participant(b, _late(), division=0)
    assert 99 in pb.league_divisions(late)[0]
    with pytest.raises(pb.ValidationError, match="No division 5"):
        pb.add_participant(b, _late(), division=5)


def test_double_league_plays_home_and_away() -> None:
    b = pb.generate_league(make_participants(4), double=True)
    late = pb.add_participant(b, _late())
    legs = Counter(
        (m.metadata["home_id"], m.metadata["away_id"])
        for m in late.matches if 99 in (m.participant1_id, m.participant2_id)
    )
    assert len(legs) == 8
    assert sum(1 for home, _ in legs if home == 99) == 4


def test_triple_play_late_entrant_plays_the_other_side() -> None:
    b = pb.generate_league(
        make_participants(6),
        divisions=[[1, 2, 3], [4, 5, 6]],
        intra_division=False,
        cross_division=CrossDivision(pairing="round_robin"),
    )
    late = pb.add_participant(b, _late(), division=0)
    assert set(_opponents(late, 99)) == {4, 5, 6}
    pb.check_invariants(late)


def test_the_new_games_are_played_the_same_way() -> None:
    b = pb.set_best_of(pb.generate_round_robin(make_participants(4)), pb.Series(3, games=("x",)))
    late = pb.add_participant(b, _late())
    mine = [m for m in late.matches if 99 in (m.participant1_id, m.participant2_id)]
    assert {(m.best_of, tuple(m.game_plan)) for m in mine} == {(3, ("x",))}


def test_refusals() -> None:
    b = pb.generate_round_robin(make_participants(4))
    with pytest.raises(pb.ValidationError, match="bye_credit"):
        pb.add_participant(b, _late(), bye_credit=pb.ByeCredit.DRAW)
    with pytest.raises(pb.ValidationError, match="division"):
        pb.add_participant(b, _late(), division=0)
    manual = pb.generate_league(make_participants(4), fixtures=[[(1, 2), (3, 4)]])
    with pytest.raises(pb.ValidationError, match="with_fixtures"):
        pb.add_participant(manual, _late())


def test_survives_a_save_and_the_input_is_untouched() -> None:
    b = pb.generate_league(make_participants(5), divisions=2)
    before = pb.bracket_to_dict(b)
    late = pb.add_participant(b, _late())
    assert pb.bracket_to_dict(b) == before
    assert pb.bracket_from_json(pb.bracket_to_json(late)) == late
