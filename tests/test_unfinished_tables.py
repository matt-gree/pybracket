"""Settling a table whose players played different numbers of matches (SettlePolicy)."""

from __future__ import annotations

from typing import Any

import pybracket as pb
import pytest

from tests.conftest import make_participants


def _pool(results: str, n: int = 5, **kwargs: Any) -> pb.Bracket:
    """A round robin where ``"1>2"`` means 1 beat 2, and every other match is still to play."""
    b = pb.generate_round_robin(make_participants(n), **kwargs)
    for result in results.split():
        winner, loser = (int(x) for x in result.split(">"))
        m = next(m for m in b.matches if {m.participant1_id, m.participant2_id} == {winner, loser})
        b = pb.report_result(b, m.id, winner)
    return b


def _order(b: pb.Bracket, **kwargs: Any) -> list[Any]:
    return [s.participant_id for s in pb.get_standings(pb.end_bracket(b, **kwargs))]


def _records(b: pb.Bracket) -> dict[Any, tuple[int, int]]:
    return {s.participant_id: (s.wins, s.losses) for s in pb.get_standings(b)}


# 5 left after one match, a win over 1. 2 and 3 never got to play them, and 4 did not either.
LEFT_EARLY = "1>2 3>1 1>4 5>1 2>3 2>4 3>4"


class TestPolicies:
    def test_the_no_show_beat_the_favourite(self) -> None:
        b = _pool(LEFT_EARLY)
        assert pb.find_no_shows(b) == [5]
        tables = pb.ending_options(b)
        assert list(tables) == list(pb.SettlePolicy)
        records = {
            policy.value: {s.participant_id: (s.wins, s.losses) for s in table}
            for policy, table in tables.items()
        }
        # As it stands, 1 has played one more match than 2 and 3, and lost it.
        assert records["total"][1] == (2, 2) and records["average"][1] == (2, 2)
        # Dropped, the three are level on the matches they all played.
        assert [records["drop_no_shows"][p] for p in (1, 2, 3)] == [(2, 1)] * 3
        # Forfeited, those who never met 5 gain a win and 1 keeps the loss.
        assert [records["forfeit_no_shows"][p] for p in (1, 2, 3)] == [(2, 2), (3, 1), (3, 1)]
        assert records["forfeit_no_shows"][5] == (1, 3)

        ranked = {policy.value: [s.participant_id for s in t] for policy, t in tables.items()}
        assert ranked["total"][0] == 1 and ranked["average"][:3] == [2, 3, 1]
        assert all(ranked[policy][-1] == 5 for policy in ranked if policy != "total")

    def test_total_rewards_playing_and_average_rewards_stopping(self) -> None:
        """1 stopped at 3-0. 2 played on, and lost one."""
        b = _pool("1>4 1>5 1>6 2>3 2>4 2>5 2>6 3>4 7>2 3>7", n=7)
        assert _order(b, no_shows=[])[0] == 2
        assert _order(b, settle="average", no_shows=[])[0] == 1

    def test_level_averages_go_to_whoever_played_more(self) -> None:
        b = _pool("3>4 3>5 1>2", n=6)
        table = pb.get_standings(pb.end_bracket(b, settle="average", no_shows=[]))
        assert [s.participant_id for s in table[:2]] == [3, 1]
        assert table[0].tiebreaker_scores == {"win_count": 1.0, "matches_played": 2.0}

    def test_points_and_run_difference_are_averaged_too(self) -> None:
        b = pb.generate_round_robin(
            make_participants(4), points=pb.PointsSystem(3, 1, 0, draws_allowed=True),
            tiebreakers=[pb.AccumulatedTiebreaker("runs", "diff")],
        )

        def play(b: pb.Bracket, a: int, c: int, runs: tuple[int, int]) -> pb.Bracket:
            m = next(m for m in b.matches if {m.participant1_id, m.participant2_id} == {a, c})
            return pb.report_result(b, m.id, a, stats={"runs": {a: runs[0], c: runs[1]}})

        b = play(play(play(b, 1, 3, (4, 0)), 1, 4, (2, 0)), 2, 3, (5, 0))
        table = pb.get_standings(pb.end_bracket(b, settle="average", no_shows=[]))
        first, second = table[0], table[1]
        assert (first.participant_id, second.participant_id) == (1, 2)  # both 3.0 a match
        assert first.points == 6.0  # the row still shows what they really have
        assert first.tiebreaker_scores == {
            "acc:points:for": 3.0, "matches_played": 2.0, "acc:runs:diff": 3.0,
        }

    @pytest.mark.parametrize("policy", list(pb.SettlePolicy))
    def test_an_even_table_is_ranked_the_same_by_all(self, policy: pb.SettlePolicy) -> None:
        b = pb.play_out(pb.generate_round_robin(make_participants(6)))
        even = [(s.participant_id, s.rank) for s in pb.get_standings(b)]
        ended = pb.end_bracket(b, settle=policy, no_shows=[])
        assert [(s.participant_id, s.rank) for s in pb.get_standings(ended)] == even

    def test_two_no_shows_who_never_met(self) -> None:
        b = _pool("1>2 1>3 2>3 1>4 1>5")
        ended = pb.end_bracket(b, settle="forfeit_no_shows")
        table = pb.get_standings(ended)
        assert [s.participant_id for s in table if s.no_show] == [4, 5]
        assert _records(ended) == {1: (4, 0), 2: (3, 1), 3: (2, 2), 4: (0, 3), 5: (0, 3)}
        between = next(m for m in ended.matches if {m.participant1_id, m.participant2_id} == {4, 5})
        assert between.status is pb.MatchStatus.NOT_NEEDED


class TestNoShows:
    def test_half_is_enough(self) -> None:
        # 4 and 5 played two of their four.
        assert pb.find_no_shows(_pool("1>2 1>3 2>3 1>4 1>5 2>4 2>5")) == []

    def test_everyone_cut_short_together(self) -> None:
        assert pb.find_no_shows(_pool("1>2 3>4", n=6)) == [5, 6]
        assert pb.find_no_shows(_pool("1>2 3>4 5>6", n=6)) == []
        assert pb.find_no_shows(_pool("", n=6)) == []

    def test_losing_by_forfeit_is_not_playing(self) -> None:
        b = _pool("1>2 1>3 2>3", n=4)
        for m in pb.get_ready_matches(b):
            b = pb.report_result(
                b, m.id, next(p for p in (m.participant1_id, m.participant2_id) if p != 4),
                advancement_type="forfeit",
            )
        assert pb.find_no_shows(b) == [4]

    def test_the_caller_decides(self) -> None:
        b = _pool(LEFT_EARLY)
        assert _order(b, settle="average", no_shows=[1])[-1] == 1
        assert _order(b, no_shows=[2])[-1] == 2  # under "total" too
        assert not any(
            s.no_show for s in pb.get_standings(pb.end_bracket(b, settle="average", no_shows=[]))
        )
        with pytest.raises(pb.ParticipantNotFoundError, match="99"):
            pb.end_bracket(b, no_shows=[99])


class TestEnding:
    @pytest.mark.parametrize("policy", list(pb.SettlePolicy))
    def test_resuming_restores_it(self, policy: pb.SettlePolicy) -> None:
        b = pb.set_best_of(pb.generate_round_robin(make_participants(5)), 3)
        for m in pb.get_ready_matches(b)[:3]:
            b = pb.report_result(b, m.id, m.participant1_id)
        b = pb.report_game(b, pb.get_ready_matches(b)[0].id, pb.get_ready_matches(b)[0].participant2_id)
        ended = pb.end_bracket(b, settle=policy, no_shows=[4, 5])
        pb.check_invariants(ended)
        again = pb.bracket_from_json(pb.bracket_to_json(ended))
        assert again == ended and pb.get_standings(again) == pb.get_standings(ended)
        back = pb.resume_bracket(again)
        assert back.matches == b.matches and back.config == b.config and back.state is b.state

    def test_a_finished_table_someone_left(self) -> None:
        b = _pool("1>2 1>3 2>3 1>4", n=4)
        b, _ = pb.withdraw(b, 4, "void_remaining")
        assert pb.is_complete(b)
        with pytest.raises(pb.BracketStateError, match="already complete"):
            pb.end_bracket(b)
        ended = pb.end_bracket(b, settle="drop_no_shows")
        assert _records(ended) == {1: (2, 0), 2: (1, 1), 3: (0, 2), 4: (0, 1)}
        assert len(pb.ending_options(b)) == 4
        assert pb.resume_bracket(ended).matches == b.matches

    def test_only_tables(self) -> None:
        elim = pb.generate_single_elim(make_participants(4))
        with pytest.raises(pb.InvalidResultError, match="has none"):
            pb.end_bracket(elim, settle="average")
        with pytest.raises(pb.ValidationError, match="SettlePolicy"):
            pb.end_bracket(elim, settle="vibes")

    def test_it_shows_in_the_drawing(self) -> None:
        text = str(pb.end_bracket(_pool(LEFT_EARLY), settle="drop_no_shows"))
        assert "ended early (drop no shows)" in text and "(no-show)" in text


def _event(place: int | None = 2) -> pb.Tournament:
    refs = [pb.SlotRef("pools", group=pb.EACH_GROUP)] if place is None else (
        pb.top_of_each_group("pools", place)
    )
    t = pb.generate_tournament(make_participants(8), [
        pb.PhaseSpec("pools", "round_robin", groups=2),
        pb.PhaseSpec("cut", "single_elim", entrants=pb.Qualification(refs)),
    ])
    # In each pool the bottom seed plays once and leaves.
    for i, b in enumerate(t.phases[0].brackets):
        last = max(p.id for p in b.participants)
        played = 0
        for m in b.matches:
            sides = (m.participant1_id, m.participant2_id)
            if last in sides:
                played += 1
                if played > 1:
                    continue
            b = pb.report_result(b, m.id, max(sides) if last in sides else min(sides))
        t.phases[0].brackets[i] = b
    return t


class TestPoolsIntoABracket:
    @pytest.mark.parametrize("policy", list(pb.SettlePolicy))
    def test_every_rule_fills_the_bracket(self, policy: pb.SettlePolicy) -> None:
        t = _event()
        done = pb.end_phase(t, "pools", settle=policy)
        cut = pb.advance_phase(done, "cut", ties="seed").phases[1].brackets[0]
        assert len(cut.participants) == 4
        if policy is not pb.SettlePolicy.TOTAL:
            assert not {7, 8} & {p.id for p in cut.participants}
        assert done.events[-1].data["settle"] == policy.value
        back = pb.resume_phase(done, "pools")
        assert [b.matches for b in back.phases[0].brackets] == [
            b.matches for b in t.phases[0].brackets
        ]

    def test_everyone_advances_with_no_shows_seeded_last(self) -> None:
        done = pb.end_phase(_event(None), "pools", settle="average")
        cut = pb.draft_phase(done, "cut").phases[1].brackets[0]
        assert {p.id for p in cut.participants if p.seed > 6} == {7, 8}
        gone, _ = pb.withdraw_participant(done, 8, "void_remaining")
        assert len(pb.draft_phase(gone, "cut").phases[1].brackets[0].participants) == 7

    def test_putting_somebody_in_who_did_not_qualify(self) -> None:
        done = pb.end_phase(_event(), "pools", settle="average")
        drafted = pb.draft_phase(done, "cut")
        ids = [p.id for p in drafted.phases[1].brackets[0].participants]
        extra = pb.advance_phase(drafted, "cut", [*ids, 8])
        assert [p.id for p in extra.phases[1].brackets[0].participants] == [*ids, 8]
        with pytest.raises(pb.ParticipantNotFoundError, match="99"):
            pb.draft_phase(done, "cut", [*ids, 99])
        gone, _ = pb.withdraw_participant(done, 8, "void_remaining")
        with pytest.raises(pb.ValidationError, match="withdrawn"):
            pb.draft_phase(gone, "cut", [*ids, 8])

    def test_no_shows_are_sorted_into_their_pools(self) -> None:
        done = pb.end_phase(_event(), "pools", settle="average", no_shows=[1, 2])
        for b in done.phases[0].brackets:
            assert pb.get_standings(b)[-1].participant_id in (1, 2)
        with pytest.raises(pb.ParticipantNotFoundError, match="99"):
            pb.end_phase(_event(), "pools", no_shows=[99])

    def test_a_finished_pool_is_left_alone_unless_named(self) -> None:
        t = _event()
        t.phases[0].brackets[0] = pb.play_out(t.phases[0].brackets[0])
        done = pb.end_phase(t, "pools", settle="average")
        assert ["ended" in b.config for b in done.phases[0].brackets] == [False, True]
        both = pb.end_phase(done, "pools", group=0, settle="average", no_shows=[1])
        assert pb.get_standings(both.phases[0].brackets[0])[-1].participant_id == 1
        with pytest.raises(pb.BracketStateError, match="revert_phase"):
            pb.end_phase(
                pb.advance_phase(done, "cut"), "pools", group=0, settle="average", no_shows=[1]
            )
        same = pb.end_phase(pb.advance_phase(done, "cut"), "pools", group=0, settle="average")
        assert same.phases[1].brackets  # the same four go through, so nothing is disturbed

    def test_the_whole_event(self) -> None:
        done = pb.end_tournament(_event(), settle="drop_no_shows")
        assert {p.participant_id for p in pb.tournament_placements(done)[-2:]} == {7, 8}
        t = pb.advance_phase(pb.end_phase(_event(), "pools"), "cut", ties="seed")
        pb.end_tournament(t, settle="average")  # an elimination is unaffected
