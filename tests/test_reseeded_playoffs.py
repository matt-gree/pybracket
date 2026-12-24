"""Playoffs reseeded after every round: each round is a phase that feeds the next."""

import random

import pybracket as pb
import pytest
from pybracket import PhaseSpec, Qualification


def field(n):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def event(n, **options):
    season = PhaseSpec("season", "round_robin")
    return pb.generate_tournament(
        field(n), [season, *pb.reseeded("cup", pb.top("season", n), teams=n, **options)]
    )


def finish(t, phase, choose):
    p = next(p for p in t.phases if p.id == phase)
    p.brackets = [pb.play_out(b, choose) for b in p.brackets]
    return t


def better(a, b):
    return min(a, b, key=lambda p: p.id)


@pytest.mark.parametrize("n", range(3, 21))
def test_the_best_left_always_plays_the_worst_left(n):
    for seed in range(4):
        rng = random.Random(seed)
        t = finish(event(n), "season", better)  # so everyone's seed is their id
        left = list(range(1, n + 1))
        for phase in [p.id for p in t.phases][1:]:
            t = pb.advance_phase(t, phase)
            size = 2 ** (len(left) - 1).bit_length()
            resting = left[: size - len(left)]
            playing = left[len(resting):]
            expected = {
                frozenset((playing[i], playing[-1 - i])) for i in range(len(playing) // 2)
            }
            t = finish(t, phase, lambda a, b, rng=rng: rng.choice((a, b)))
            board = next(p for p in t.phases if p.id == phase).brackets[0]
            assert not pb.bracket_violations(board)
            played = [m for m in board.matches if m.loser_id is not None]
            assert {frozenset((m.winner_id, m.loser_id)) for m in played} == expected
            left = sorted(resting + [m.winner_id for m in played])
        assert len(left) == 1
        final = pb.tournament_placements(t)
        assert (final[0].participant_id, final[0].position_label) == (left[0], "1st")
        assert sorted(p.participant_id for p in final) == list(range(1, n + 1))


def test_phase_names_and_the_final_keeps_the_name():
    assert [p.id for p in event(7).phases] == ["season", "cup round 1", "cup round 2", "cup"]
    assert [p.id for p in event(3).phases] == ["season", "cup round 1", "cup"]


def test_two_conferences_feed_one_final():
    def seven(c):
        return pb.best_of_place("season", 1, 4, conference=c) + pb.wild_cards(
            "season", 3, conference=c
        )

    config = {"conferences": 2, "matchups": pb.Matchups(division=2, conference=1)}
    t = pb.generate_tournament(field(32), [
        PhaseSpec("season", "league", groups=8, config=config),
        *pb.reseeded("AFC", seven(0), teams=7),
        *pb.reseeded("NFC", seven(1), teams=7),
        PhaseSpec("Super Bowl", "single_elim",
                  entrants=Qualification([pb.place("AFC", 1), pb.place("NFC", 1)])),
    ])
    rng = random.Random(1)
    for i, phase in enumerate([p.id for p in t.phases]):
        t = pb.advance_phase(t, phase, ties="seed") if i else t
        t = finish(t, phase, lambda a, b: rng.choice((a, b)))
    assert pb.tournament_from_json(pb.tournament_to_json(t)) == t
    assert pb.get_winner(t.phases[-1].brackets[0]) is not None


def test_too_few_teams_is_refused():
    with pytest.raises(pb.ValidationError, match="at least 3"):
        pb.reseeded("cup", pb.top("season", 2), teams=2)


@pytest.mark.parametrize(("n", "left"), [(3, 2), (5, 4), (6, 4), (6, 2), (7, 4), (13, 8), (13, 4)])
def test_a_round_with_byes_can_stop_early(n, left):
    b = pb.play_out(pb.generate_single_elim(field(n), survivors=left), better)
    assert pb.is_complete(b) and pb.get_winner(b) is None
    placed = pb.get_placements(b)
    assert [p.participant_id for p in placed[:left]] == list(range(1, left + 1))
    assert {p.position_label for p in placed[:left]} == {f"Top {left}"}
    assert len(placed) == n
    assert pb.reseed(pb.generate_single_elim(field(n), survivors=left), list(range(n, 0, -1)))


@pytest.mark.parametrize(("n", "left"), [(5, 5), (5, 8), (3, 4), (7, 3)])
def test_more_survivors_than_players_is_still_refused(n, left):
    with pytest.raises(pb.ValidationError, match="survivors"):
        pb.generate_single_elim(field(n), survivors=left)
