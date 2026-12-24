"""Two half seasons feeding one final, and phases that keep or choose their groups."""

from collections import Counter

import pybracket as pb
import pytest
from pybracket import PhaseSpec, Qualification

DIVISIONS = [[1, 2, 3, 4], [5, 6, 7, 8]]
RULES = {"matchups": pb.Matchups(division=2, others=1)}


def field(n=8):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def season(spares=(), config=RULES, groups=DIVISIONS, fall=None):
    return pb.generate_tournament(field(), [
        PhaseSpec("spring", "league", group_assignment=groups, config=config),
        PhaseSpec("fall", "league", group_assignment="same", config=fall or config,
                  entrants=Qualification(pb.all_of("spring"), "rank")),
        PhaseSpec("final", "single_elim", entrants=Qualification(
            [pb.place("spring", 1), pb.place("fall", 1)], "manual", spares=list(spares))),
    ])


def play(t, i, order):
    """Finish a phase with whoever is earlier in ``order`` winning."""
    rank = {pid: k for k, pid in enumerate(order)}
    t.phases[i].brackets = [
        pb.play_out(b, lambda x, y: min(x, y, key=lambda p: rank[p.id]))
        for b in t.phases[i].brackets
    ]
    return t


def both_halves(t, spring, fall):
    t = pb.advance_phase(play(t, 0, spring), "fall")
    return play(t, 1, fall)


def entrants(t, i=2):
    return [p.id for p in t.phases[i].brackets[0].participants]


def hosts(b):
    return Counter((m.metadata["home_id"], m.metadata["away_id"]) for m in b.matches)


UP, DOWN = list(range(1, 9)), list(range(8, 0, -1))


def test_each_half_sends_its_winner():
    t = both_halves(season(spares=pb.places("fall", 2, 8)), UP, DOWN)
    assert entrants(pb.advance_phase(t, "final")) == [1, 8]


def test_winning_both_halves_brings_in_the_first_spare():
    t = both_halves(season(spares=pb.places("fall", 2, 8)), UP, UP)
    assert entrants(pb.advance_phase(t, "final")) == [1, 2]


def test_a_spare_who_is_already_in_is_passed_over():
    t = both_halves(season(spares=[pb.place("spring", 1), pb.place("spring", 3)]), UP, UP)
    assert entrants(pb.advance_phase(t, "final")) == [1, 3]


def test_without_spares_the_error_says_they_have_won():
    t = both_halves(season(), UP, UP)
    with pytest.raises(pb.ValidationError, match="1 earned every place in it.*spares"):
        pb.draft_phase(t, "final")


def test_level_spares_are_a_tie_to_settle():
    config = {"matchups": pb.Matchups(division=1, others=1), "tiebreakers": []}
    t = both_halves(season(spares=pb.places("fall", 2, 8), config=config, groups=[UP]), UP, UP)
    b = t.phases[1].brackets[0]
    [m] = [m for m in b.matches if {m.participant1_id, m.participant2_id} == {2, 3}]
    [n] = [m for m in b.matches if {m.participant1_id, m.participant2_id} == {2, 8}]
    # 3 beats 2, and 2 loses to nobody else, so 2 and 3 are level with one more loss for 3.
    b, _ = pb.edit_result(b, m.id, 3)
    [o] = [m for m in b.matches if {m.participant1_id, m.participant2_id} == {3, 4}]
    b, _ = pb.edit_result(b, o.id, 4)
    b, _ = pb.edit_result(b, n.id, 2)
    t.phases[1].brackets[0] = pb.set_tiebreakers(b, [pb.WinCountTiebreaker()])
    [tie] = pb.cutoff_ties(t, "final")
    assert tie.seats == 1 and {2, 3} <= set(tie.participant_ids)
    with pytest.raises(pb.CutoffTieError):
        pb.draft_phase(t, "final")
    order = [3, *(pid for pid in tie.participant_ids if pid != 3)]
    assert entrants(pb.draft_phase(pb.break_tie(t, "fall", order), "final")) == [1, 3]


def test_a_correction_that_changes_the_spare_is_guarded():
    t = both_halves(season(spares=pb.places("fall", 2, 8)), UP, UP)
    t = pb.advance_phase(t, "final")
    b = t.phases[1].brackets[0]
    lost = [m for m in b.matches if m.winner_id == 2]
    for m in lost[:-1]:
        b, _ = pb.edit_result(b, m.id, m.loser_id)
    t.phases[1].brackets[0] = b
    assert pb.dependent_phases(t, "fall") == ["final"]


def test_a_phase_with_spares_cannot_open_early():
    t = pb.advance_phase(play(season(spares=pb.places("fall", 2, 8)), 0, UP), "fall")
    with pytest.raises(pb.ValidationError, match="has spares"):
        pb.draft_phase(t, "final", early=True)


def test_the_second_half_keeps_the_divisions_and_swaps_the_venues():
    t = pb.advance_phase(play(season(), 0, [3, 8, 1, 6, 2, 5, 4, 7]), "fall")
    first, second = (t.phases[i].brackets[0] for i in (0, 1))
    assert [sorted(r) for r in second.config["divisions"]] == DIVISIONS
    assert {(b, a): n for (a, b), n in hosts(first).items()} == hosts(second)
    assert not pb.bracket_violations(second)
    for one, two in zip(first.matches, second.matches, strict=True):
        assert one.round_number == two.round_number
        assert one.metadata["division"] == two.metadata["division"]
    draft = pb.draft_phase(play(season(), 0, UP), "fall").phases[1].brackets[0]
    assert hosts(pb.reseed(draft, DOWN)) == hosts(draft)  # and a rebuild keeps it


def test_different_rules_or_a_departure_make_a_new_schedule():
    fall = {"matchups": pb.Matchups(division=1, others=1)}
    t = pb.advance_phase(play(season(fall=fall), 0, UP), "fall")
    assert len(t.phases[1].brackets[0].matches) == 28
    t = play(season(), 0, UP)
    t, _ = pb.withdraw_participant(t, 8, "forfeit_remaining")
    t = pb.advance_phase(t, "fall")
    assert 8 not in entrants(t, 1)
    assert not pb.bracket_violations(t.phases[1].brackets[0])


def test_groups_chosen_by_hand_work_for_pools_too():
    t = pb.generate_tournament(field(), [
        PhaseSpec("pools", "round_robin", group_assignment=[[8, 1, 2], [3, 4, 5, 6, 7]]),
        PhaseSpec("again", "round_robin", group_assignment="same",
                  entrants=Qualification(pb.top_of_each_group("pools", 2))),
    ])
    assert t.phases[0].groups == 2
    assert [[p.id for p in b.participants] for b in t.phases[0].brackets] == [
        [1, 2, 8], [3, 4, 5, 6, 7]
    ]
    t = pb.advance_phase(play(t, 0, UP), "again")
    assert [[p.id for p in b.participants] for b in t.phases[1].brackets] == [[1, 2], [3, 4]]
    assert pb.tournament_from_json(pb.tournament_to_json(t)) == t


@pytest.mark.parametrize(("groups", "assignment", "says"), [
    (1, "snek", "'snake', 'same' or a list"),
    (1, "same", "no groups to keep"),
    (3, [[1, 2, 3, 4], [5, 6, 7, 8]], "makes 2"),
    (1, [[1, 2, 3, 4], [4, 5, 6, 7, 8]], "more than one group"),
    (1, [[1, 2, 3, 4], [5, 6, 7]], "no group for"),
])
def test_a_wrong_group_assignment_is_refused(groups, assignment, says):
    with pytest.raises(pb.ValidationError, match=says):
        pb.generate_tournament(
            field(), [PhaseSpec("p", "round_robin", groups=groups, group_assignment=assignment)]
        )


def test_spares_survive_a_save():
    t = season(spares=pb.places("fall", 2, 8))
    assert pb.tournament_from_json(pb.tournament_to_json(t)) == t
