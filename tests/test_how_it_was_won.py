"""Points for how a match was won, and records inside a division or conference."""

import random

import pybracket as pb
import pytest

HOCKEY = pb.PointsSystem(win=2, loss=0, draws_allowed=False, decided_in={"overtime": (2, 1)})
SETS = pb.PointsSystem(win=3, loss=0, scores={(2, 1): (2, 1)})


def field(n):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def row(b, pid):
    return next(s for s in pb.get_standings(b) if s.participant_id == pid)


def league(n=4, **options):
    return pb.generate_league(field(n), **options)


def sides(b, match_id=1):
    m = b.matches[match_id - 1]
    return m.participant1_id, m.participant2_id


def test_an_overtime_loss_is_worth_a_point():
    b = league(points=HOCKEY)
    a, c = sides(b)
    b = pb.report_result(b, 1, a, decided_in="overtime")
    assert (row(b, a).points, row(b, c).points) == (2, 1)
    assert row(b, c).decided_in == {"overtime": (0, 1)} and row(b, c).losses == 1
    assert "(overtime)" in str(b)
    assert pb.match_rows(b)[0].decided_in == "overtime"
    again = pb.bracket_from_json(pb.bracket_to_json(b))
    assert again == b and row(again, c).points == 1


def test_an_unlisted_label_is_a_plain_result_that_the_table_still_counts():
    b = league(points=HOCKEY)
    a, c = sides(b)
    b = pb.report_result(b, 1, a, decided_in="mercy")
    assert (row(b, a).points, row(b, c).points) == (2, 0)
    assert row(b, a).decided_in == {"mercy": (1, 0)}


def test_the_last_game_says_how_a_series_was_decided():
    b = pb.set_best_of(league(points=HOCKEY), 3)
    a, c = sides(b)
    b = pb.report_game(b, 1, c, decided_in="overtime")
    b = pb.report_game(pb.report_game(b, 1, a), 1, a)
    assert (row(b, a).points, row(b, c).points) == (2, 0)
    b, _ = pb.edit_game(b, 1, 3, a, decided_in="overtime")
    assert row(b, c).points == 1
    b, _ = pb.edit_game(b, 1, 3, a, decided_in="")
    assert row(b, c).points == 0


def test_going_the_distance_is_worth_less():
    b = pb.set_best_of(league(points=SETS), 3)
    a, c = sides(b)
    for w in (c, a, c):  # the second side wins 2-1
        b = pb.report_game(b, 1, w)
    d, e = sides(b, 2)
    for w in (d, d):
        b = pb.report_game(b, 2, w)
    assert [row(b, pid).points for pid in (c, a, d, e)] == [2, 1, 3, 0]


def test_a_forfeit_is_always_a_plain_win():
    b = pb.set_best_of(league(points=SETS), 3)
    a, c = sides(b)
    b = pb.report_game(pb.report_game(b, 1, a), 1, c)
    b = pb.end_series(b, 1, a, advancement_type="forfeit")
    assert (row(b, a).points, row(b, c).points) == (3, 0)


def test_undoing_or_correcting_a_result_takes_the_label_with_it():
    start = league(points=HOCKEY)
    a, c = sides(start)
    b = pb.report_result(start, 1, a, decided_in="overtime")
    undone, _ = pb.unwind_result(b, 1)
    assert undone.matches[0].decided_in is None
    kept, _ = pb.edit_result(b, 1, a, stats={"runs": (3, 2)})
    assert row(kept, c).points == 1
    flipped, _ = pb.edit_result(b, 1, c)
    assert (row(flipped, a).points, row(flipped, c).points) == (0, 2)
    cleared, _ = pb.edit_result(b, 1, a, decided_in="")
    assert row(cleared, c).points == 0


def test_a_batch_and_a_phase_take_it_too():
    b = league(points=HOCKEY)
    a, c = sides(b)
    b = pb.report_results(b, [pb.MatchResult(1, a, decided_in="overtime")])
    assert row(b, c).points == 1
    t = pb.generate_tournament(
        field(4), [pb.PhaseSpec("season", "league", config={"points": HOCKEY.to_spec()})]
    )
    a, c = sides(t.phases[0].brackets[0])
    t.phases[0].brackets[0] = pb.report_result(t.phases[0].brackets[0], 1, a)
    t = pb.edit_phase_result(t, "season", 1, a, decided_in="overtime")
    assert row(t.phases[0].brackets[0], c).points == 1


def test_points_add_up_over_a_random_season():
    system = pb.PointsSystem(
        win=3, draw=1, loss=0, scores={(2, 1): (2, 1)}, decided_in={"extras": (2.5, 0.5)}
    )
    for seed in range(20):
        rng = random.Random(seed)
        b = pb.set_best_of(league(6, points=system), 3)
        total = {p.id: 0.0 for p in b.participants}
        for m in list(b.matches):
            pair = (m.participant1_id, m.participant2_id)
            score, label = dict.fromkeys(pair, 0), None
            while max(score.values()) < 2:
                w, label = rng.choice(pair), rng.choice((None, "extras"))
                score[w] += 1
                b = pb.report_game(b, m.id, w, decided_in=label)
            won, lost = max(pair, key=score.get), min(pair, key=score.get)
            worth = (2.5, 0.5) if label else (2, 1) if score[lost] else (3, 0)
            total[won] += worth[0]
            total[lost] += worth[1]
        assert {s.participant_id: s.points for s in pb.get_standings(b)} == total


@pytest.mark.parametrize("bad", [
    {"scores": {(1, 2): (2, 1)}}, {"scores": {(2, 1): 2}}, {"decided_in": {"overtime": 1}},
])
def test_a_wrong_table_is_refused(bad):
    with pytest.raises(pb.ValidationError):
        pb.PointsSystem(**bad)
    spec = {"scores": {"2:1": [2, 1]}}
    with pytest.raises(pb.ValidationError):
        league(points=pb.PointsSystem.from_spec(spec))


def test_records_inside_a_division_and_a_conference():
    chain = [pb.RecordTiebreaker("division"), pb.RecordTiebreaker("conference"),
             pb.AccumulatedTiebreaker("runs", within="division")]
    for seed in range(20):
        rng = random.Random(seed)
        b = league(16, divisions=4, conferences=2, tiebreakers=chain,
                   matchups=pb.Matchups(division=2, conference=1, others=pb.Pick(3)))
        division = {pid: d for d, ids in enumerate(b.config["divisions"]) for pid in ids}
        for m in list(b.matches):
            pair = (m.participant1_id, m.participant2_id)
            b = pb.report_result(b, m.id, rng.choice(pair), stats={"runs": (
                rng.randrange(9), rng.randrange(9))})
        for s in pb.get_standings(b):
            mine = [m for m in b.matches if s.participant_id in (m.winner_id, m.loser_id)]

            def share(inside, mine=mine, pid=s.participant_id):
                those = [m for m in mine if inside(m.winner_id, m.loser_id)]
                return sum(m.winner_id == pid for m in those) / len(those)

            in_division = share(lambda x, y, of=division: of[x] == of[y])
            in_conference = share(lambda x, y, of=division: of[x] // 2 == of[y] // 2)
            runs = sum(
                v if pid == s.participant_id else -v
                for m in mine if division[m.winner_id] == division[m.loser_id]
                for pid, v in m.stats["runs"].items()
            )
            assert s.tiebreaker_scores["record:division"] == pytest.approx(in_division)
            assert s.tiebreaker_scores["record:conference"] == pytest.approx(in_conference)
            assert s.tiebreaker_scores["acc:runs:diff:division"] == runs
        keys = [(-s.wins, *(-v for k, v in s.tiebreaker_scores.items() if k != "win_count"))
                for s in pb.get_standings(b)]
        assert keys == sorted(keys)
        assert pb.get_standings(pb.bracket_from_json(pb.bracket_to_json(b))) == pb.get_standings(b)


def test_a_table_without_divisions_counts_every_match():
    b = pb.play_out(pb.generate_round_robin(field(5)), lambda a, b: a)
    b = pb.set_tiebreakers(b, [pb.RecordTiebreaker("division"), pb.RecordTiebreaker()])
    for s in pb.get_standings(b):
        assert s.tiebreaker_scores["record:division"] == s.tiebreaker_scores["record"] == s.wins / 4


def test_an_unknown_scope_is_refused():
    with pytest.raises(pb.ValidationError, match="within"):
        pb.RecordTiebreaker("league")
