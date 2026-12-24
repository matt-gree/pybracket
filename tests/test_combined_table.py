"""One table over several phases ("spring+fall"), and records against common opponents."""

import random
from collections import Counter

import pybracket as pb
import pytest
from pybracket import PhaseSpec, Qualification

RULES = {"matchups": pb.Matchups(division=2, others=1), "points": pb.PointsSystem(2, 1, 0)}
BOTH = "spring+fall"


def field(n=8):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def season(rules=RULES, fall=RULES, sources=None, seeding="manual", first="league"):
    split = first == "league"
    return pb.generate_tournament(field(), [
        PhaseSpec("spring", first, groups=2 if split else 1, config=rules),
        PhaseSpec("fall", "league", group_assignment="same" if split else "snake", config=fall,
                  entrants=Qualification(pb.all_of("spring"), "rank")),
        PhaseSpec("final", "single_elim", entrants=sources or Qualification(
            [pb.place("spring#0", 1), pb.place("fall#0", 1)], seeding,
            spares=pb.places(f"{BOTH}#0", 1, 4))),
    ])


def play(t, i, choose):
    t.phases[i].brackets = [pb.play_out(b, choose) for b in t.phases[i].brackets]
    return t


def played(seed=0, **options):
    rng = random.Random(seed)
    t = play(season(**options), 0, lambda a, b: rng.choice((a, b)))
    return play(pb.advance_phase(t, "fall", ties="seed"), 1, lambda a, b: rng.choice((a, b)))


def test_the_table_adds_up_both_halves():
    for seed in range(10):
        t = played(seed)
        won = Counter(m.winner_id for p in t.phases[:2] for m in p.brackets[0].matches)
        table = pb.phase_standings(t, BOTH)
        assert {s.participant_id: s.wins for s in table} == {i: won[i] for i in range(1, 9)}
        assert all(s.points == 2 * s.wins and s.wins + s.losses == 20 for s in table)
        for g in (0, 1):
            ids = [s.participant_id for s in pb.phase_standings(t, BOTH, g)]
            assert sorted(ids) == sorted(t.phases[1].brackets[0].config["divisions"][g])
            assert [r.participant_id for r in pb.phase_results(t, BOTH, g)] == ids
        assert pb.phase_standings(t, "fall") == pb.get_standings(t.phases[1].brackets[0])


def test_the_best_overall_record_replaces_a_double_winner():
    doubles = 0
    for seed in range(60):
        t = played(seed)
        one, two = (pb.phase_standings(t, p, 0)[0].participant_id for p in ("spring", "fall"))
        over_the_year = [s.participant_id for s in pb.phase_standings(t, BOTH, 0)]
        t = pb.advance_phase(t, "final", ties="seed")
        final = [p.id for p in t.phases[2].brackets[0].participants]
        best = next(pid for pid in over_the_year if pid != one)
        assert final == [one, best if one == two else two]
        doubles += one == two
        assert pb.tournament_from_json(pb.tournament_to_json(t)) == t
        assert len(pb.tournament_placements(play(t, 2, lambda a, b: a))) == 8
    assert doubles > 5


def test_points_taken_off_in_either_half_count():
    t = played()
    before = {s.participant_id: s.points for s in pb.phase_standings(t, BOTH)}
    t = pb.adjust_phase_points(t, "spring", 3, -2, reason="no-show")
    t = pb.adjust_phase_points(t, "fall", 3, -1, reason="late")
    s = next(s for s in pb.phase_standings(t, BOTH) if s.participant_id == 3)
    assert (s.points, s.adjustment_reason) == (before[3] - 3, "no-show; late")


def test_a_tie_on_the_combined_table_is_settled_by_its_name():
    table = Qualification(pb.top(BOTH, 1) + pb.top("spring", 1), "manual")
    rules = {"matchups": pb.Matchups(division=1, others=1), "tiebreakers": [pb.WinCountTiebreaker()]}
    for seed in range(40):
        t = played(seed, rules=rules, fall=rules, sources=table)
        ties = [tie for tie in pb.cutoff_ties(t, "final") if tie.phase == BOTH]
        if ties:
            break
    order = list(reversed(ties[0].participant_ids))
    t = pb.break_tie(t, BOTH, order)
    assert not [tie for tie in pb.cutoff_ties(t, "final") if tie.phase == BOTH]


def test_a_correction_to_the_first_half_sees_the_final():
    sources = Qualification(pb.top(BOTH, 2), "manual")
    t = pb.advance_phase(played(sources=sources), "final", ties="seed")
    assert pb.dependent_phases(t, "spring") == ["fall", "final"]
    table = [s.participant_id for s in pb.phase_standings(t, BOTH)]
    with pytest.raises(pb.BracketStateError, match=r"revert_phase \['final'\]"):
        pb.adjust_phase_points(t, "spring", table[0], -40)
    pb.adjust_phase_points(t, "spring", table[-1], -1)  # changes nobody's place in the final


def test_the_first_half_can_be_corrected_during_the_second():
    t = play(season(), 0, lambda a, b: min(a, b, key=lambda p: p.id))
    t = pb.advance_phase(t, "fall")
    m = next(m for m in t.phases[0].brackets[0].matches if m.loser_id == 2)
    t = pb.edit_phase_result(t, "spring", m.id, 2)  # which reorders the first half's table
    assert t.phases[0].brackets[0].matches[m.id - 1].winner_id == 2


def test_a_round_robin_and_a_league_make_one_table():
    plain = {"points": pb.PointsSystem(2, 1, 0)}
    t = played(rules=plain, fall=plain, first="round_robin",
               sources=Qualification(pb.top(BOTH, 4), "rank"))
    assert all(s.wins + s.losses == 14 for s in pb.phase_standings(t, BOTH))
    assert len(pb.advance_phase(t, "final", ties="seed").phases[2].brackets[0].participants) == 4


def test_an_ended_half_counts_what_was_played():
    t = play(season(sources=Qualification(pb.top(BOTH, 2))), 0, lambda a, b: a)
    t = pb.advance_phase(t, "fall", ties="seed")
    b = t.phases[1].brackets[0]
    t.phases[1].brackets[0] = pb.report_result(b, 1, b.matches[0].participant1_id)
    t = pb.end_phase(t, "fall")
    assert sum(s.wins for s in pb.phase_standings(t, BOTH)) == 41
    assert pb.is_phase_draftable(t, "final")


def test_what_cannot_be_added_up_is_refused():
    def build(first, sources):
        return pb.generate_tournament(field(), [
            PhaseSpec("a", *first), PhaseSpec("b", "league", entrants=Qualification(pb.all_of("a"))),
            PhaseSpec("c", "single_elim", entrants=Qualification(sources)),
        ])

    for first in (("swiss",), ("single_elim",), ("round_robin", 2)):
        with pytest.raises(pb.ValidationError, match="adds up tables"):
            build(first, pb.top("a+b", 2))
    for wrong in ("a+x", "a+a"):
        with pytest.raises(pb.ValidationError, match="not an earlier phase"):
            build(("league",), pb.top(wrong, 2))
    other = {**RULES, "points": pb.PointsSystem(3, 1, 0)}
    with pytest.raises(pb.ValidationError, match="different points"):
        pb.phase_standings(played(fall=other), BOTH)
    with pytest.raises(pb.BracketStateError, match="hasn't been built"):
        pb.phase_standings(season(), BOTH)
    overlapping = Qualification(pb.top(BOTH, 2) + pb.top("fall", 2))
    t = pb.advance_phase(play(season(sources=overlapping), 0, lambda a, b: a), "fall", ties="seed")
    with pytest.raises(pb.ValidationError, match="two ways"):
        pb.draft_phase(t, "final", early=True)


def test_common_opponents_against_a_count_by_hand():
    chain = [pb.WinCountTiebreaker(), pb.CommonOpponentsTiebreaker(minimum=3)]
    separated = 0
    for seed in range(40):
        rng = random.Random(seed)
        b = pb.generate_league(field(12), matchups=pb.Matchups(matches=7, seed=seed),
                               tiebreakers=chain, points=None)
        for m in b.matches:
            b = pb.report_result(b, m.id, rng.choice((m.participant1_id, m.participant2_id)))
        table = pb.get_standings(b)
        for wins in {s.wins for s in table}:
            tied = [s for s in table if s.wins == wins]
            results = {s.participant_id: [
                (m.loser_id if m.winner_id == s.participant_id else m.winner_id,
                 m.winner_id == s.participant_id)
                for m in b.matches if s.participant_id in (m.winner_id, m.loser_id)
            ] for s in tied}
            shared = set.intersection(*({o for o, _ in r} for r in results.values()))
            counted = {pid: [w for o, w in r if o in shared] for pid, r in results.items()}
            if len(tied) == 1 or min(map(len, counted.values())) < 3:
                assert len({s.rank for s in tied}) == 1
                continue
            share = [sum(counted[s.participant_id]) / len(counted[s.participant_id]) for s in tied]
            assert share == sorted(share, reverse=True)
            assert len({s.rank for s in tied}) == len(set(share))
            separated += len(set(share)) > 1
        assert pb.get_standings(pb.bracket_from_json(pb.bracket_to_json(b))) == table
    assert separated > 5


def test_common_opponents_needs_a_real_minimum():
    with pytest.raises(pb.ValidationError, match="minimum"):
        pb.CommonOpponentsTiebreaker(0)
