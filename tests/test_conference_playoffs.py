"""Playoff seats by conference: division winners, wild cards, and places in a conference's table."""

import copy
import random

import pybracket as pb
import pytest
from pybracket import SlotRef
from pybracket.tournament.qualifying import resolve
from pybracket.tournament.wiring import find_phase

LEAGUE = {"conferences": 2, "matchups": pb.Matchups(division=2, conference=1, others=0)}


def field(n):
    return [pb.Participant(id=i, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def seats(conference, winners=2, cards=2):
    return pb.best_of_place("season", 1, winners, conference=conference) + pb.wild_cards(
        "season", cards, conference=conference
    )


def event(n=16, groups=4, config=LEAGUE, seeding="snake", **phases):
    """A season, then one bracket per conference, then the final."""
    specs = [pb.PhaseSpec("season", "league", groups=groups, config=dict(config))]
    for name, sources in (phases or {"east": seats(0), "west": seats(1)}).items():
        specs.append(
            pb.PhaseSpec(name, "single_elim", entrants=pb.Qualification(sources, seeding=seeding))
        )
    return pb.generate_tournament(field(n), specs)


def play(t, phase, rng=None, winner=None):
    """Finish a phase: at random, by a rule, or with the better seed winning."""
    def better(a, b):
        return min(a, b, key=lambda p: p.id)

    if rng:
        winner = lambda a, b: rng.choice((a, b))  # noqa: E731
    t = copy.deepcopy(t)
    p = find_phase(t, phase)
    p.brackets = [pb.play_out(b, winner or better) for b in p.brackets]
    return t


def ids(t, phase):
    return [p.id for p in find_phase(t, phase).brackets[0].participants]


def test_the_winners_come_first_then_the_best_of_the_rest():
    for seed in range(12):
        t = play(event(), "season", random.Random(seed))
        league = t.phases[0].brackets[0]
        for c, name in enumerate(("east", "west")):
            t = pb.draft_phase(t, name, ties="seed")
            rosters = [league.config["divisions"][d] for d in pb.league_conferences(league)[c]]
            table = [s.participant_id for s in pb.conference_standings(league, c)]
            tops = [pb.division_standings(league, d) for d in pb.league_conferences(league)[c]]
            sure = all(rows[0].rank < rows[1].rank for rows in tops)
            got = ids(t, name)
            assert len(set(got)) == 4 and set(got) <= {pid for r in rosters for pid in r}
            assert {pid for r in rosters for pid in got[:2] if pid in r}
            assert sum(got[0] in r for r in rosters) == 1 != (got[1] in next(
                r for r in rosters if got[0] in r))
            if sure:
                winners = [rows[0].participant_id for rows in tops]
                assert set(got[:2]) == set(winners)
                wins = {s.participant_id: s.wins for s in pb.get_standings(league)}
                rest = sorted((wins[pid] for pid in table if pid not in winners), reverse=True)
                assert [wins[pid] for pid in got[2:]] == rest[:2]
                assert wins[got[0]] >= wins[got[1]]


def test_a_season_runs_through_to_a_final():
    t = pb.generate_tournament(field(16), [
        pb.PhaseSpec("season", "league", groups=4, config=dict(LEAGUE)),
        pb.PhaseSpec("east", "single_elim", entrants=pb.Qualification(seats(0))),
        pb.PhaseSpec("west", "single_elim", entrants=pb.Qualification(seats(1))),
        pb.PhaseSpec("final", "single_elim",
                     entrants=pb.Qualification(pb.top("east", 1) + pb.top("west", 1))),
    ])
    t = play(t, "season")
    for name in ("east", "west", "final"):
        t = pb.publish_phase(pb.draft_phase(t, name), name)
        t = play(t, name)
    league = t.phases[0].brackets[0]
    champions = [pb.conference_standings(league, c)[0].participant_id for c in (0, 1)]
    assert set(ids(t, "final")) == set(champions)
    assert pb.tournament_from_dict(pb.tournament_to_dict(t)) == t


def test_a_strong_division_can_take_every_wild_card():
    t = play(event(), "season")
    league = t.phases[0].brackets[0]
    first, second = (league.config["divisions"][d] for d in pb.league_conferences(league)[0])
    # Redo it with the whole first division beating the second.
    t = play(event(), "season", winner=lambda a, b: min(
        a, b, key=lambda p: (p.id in second, p.id)))
    got = ids(pb.draft_phase(t, "east"), "east")
    assert got == [first[0], second[0], first[1], first[2]]


def test_places_in_the_conference_table_ignore_the_divisions():
    t = play(event(east=pb.top("season", 6, conference=0)), "season")
    league = t.phases[0].brackets[0]
    table = [s.participant_id for s in pb.conference_standings(league, 0)]
    assert ids(pb.draft_phase(t, "east", ties="seed"), "east") == table[:6]


def test_wild_cards_across_a_whole_league_and_across_pools():
    league = event(12, 3, {}, playoff=pb.top_of_each_group("season", 1)
                   + pb.wild_cards("season", 5))
    league = pb.draft_phase(play(league, "season"), "playoff", ties="seed")
    assert len(set(ids(league, "playoff"))) == 8
    pools = pb.generate_tournament(field(16), [
        pb.PhaseSpec("pools", "round_robin", groups=4),
        pb.PhaseSpec("bracket", "single_elim", entrants=pb.Qualification(
            pb.top_of_each_group("pools", 1) + pb.wild_cards("pools", 2, after=1))),
    ])
    pools = play(pools, "pools")
    pools = pb.draft_phase(pools, "bracket", ties="seed")
    winners = [pb.phase_results(pools, "pools", g)[0].participant_id for g in range(4)]
    seconds = {pb.phase_results(pools, "pools", g)[1].participant_id for g in range(4)}
    got = ids(pools, "bracket")
    assert set(got[:4]) == set(winners)
    assert set(got[4:]) <= seconds


def test_opened_early_it_ends_up_as_if_opened_late():
    for seed in range(6):
        t = event()
        early = pb.draft_phase(t, "east", early=True)
        names = [p.name for p in early.phases[1].brackets[0].participants]
        assert names == [
            "season C0 1sts#1", "season C0 1sts#2",
            "season C0 wild card #1", "season C0 wild card #2",
        ]
        both = pb.draft_phase(early, "west", early=True)
        waiting = [p.id for x in both.phases[1:] for p in x.brackets[0].participants]
        assert len(set(waiting)) == 8 and all(-(2**31) < uid < 0 for uid in waiting)
        done = play(early, "season", random.Random(seed))
        done = pb.fill_phase(done, "east", ties="seed")
        late = pb.draft_phase(play(t, "season", random.Random(seed)), "east", ties="seed")
        assert ids(done, "east") == ids(late, "east")


def test_a_tie_for_the_last_wild_card_is_reported_and_can_be_broken():
    for seed in range(200):
        t = play(event(), "season", random.Random(seed))
        ties = [x for x in pb.cutoff_ties(t, "east") if x.group is None]
        if ties:
            break
    tie = ties[0]
    assert tie.conference == 0
    with pytest.raises(pb.CutoffTieError, match="conference 0"):
        pb.draft_phase(t, "east")
    order = list(reversed(tie.participant_ids))
    while ties := pb.cutoff_ties(t, "east"):
        t = pb.break_tie(t, "season", list(reversed(ties[0].participant_ids)))
    got = ids(pb.draft_phase(t, "east"), "east")
    assert [pid for pid in order if pid in got] == order[:tie.seats]


def test_a_tie_for_a_division_holds_up_the_wild_cards():
    """Whoever loses the tie joins the wild card race, so it has to be settled first."""
    t = event(8, 4, LEAGUE, east=pb.wild_cards("season", 2, conference=0))
    b = t.phases[0].brackets[0]
    for m in b.matches:
        b = pb.report_result(b, m.id, m.metadata["home_id"])
    t.phases[0].brackets[0] = b
    # Two-team divisions, each split one all, so both are level for first inside them.
    ties = pb.cutoff_ties(t, "east")
    assert ties
    held = resolve(t, t.phases[1])
    assert held.waiting


def test_a_withdrawal_lets_the_next_team_up():
    t = play(event(), "season")
    before = ids(pb.draft_phase(t, "east"), "east")
    gone, _ = pb.withdraw_participant(t, before[2], "forfeit_remaining")
    after = ids(pb.draft_phase(gone, "east", ties="seed"), "east")
    assert before[2] not in after and len(after) == 4
    assert after[:3] == [before[0], before[1], before[3]]


def test_a_correction_is_refused_only_if_it_changes_who_is_in():
    refused = 0
    for seed in range(3):
        t = play(event(), "season", random.Random(seed))
        built = pb.publish_phase(pb.draft_phase(t, "east", ties="seed"), "east")
        for m in t.phases[0].brackets[0].matches[::4]:
            other = m.loser_id
            again = copy.deepcopy(t)
            fixed, _ = pb.edit_result(t.phases[0].brackets[0], m.id, other)
            again.phases[0].brackets[0] = fixed
            moved = ids(pb.draft_phase(again, "east", ties="seed"), "east") != ids(built, "east")
            assert bool(pb.edit_changes_advancement(built, "season", m.id, other)) == moved
            refused += moved
    assert refused


@pytest.mark.parametrize("sources", [
    pb.top("season", 2, conference=0) + pb.wild_cards("season", 2, conference=0),
    pb.top("season", 2) + pb.top("season", 2, conference=1),
    pb.top_of_each_group("season", 2) + pb.wild_cards("season", 2),
])
def test_seats_that_could_go_to_one_team_twice_cannot_open_early(sources):
    with pytest.raises(pb.ValidationError, match="two ways"):
        pb.draft_phase(event(playoff=sources), "playoff", early=True)


@pytest.mark.parametrize("sources", [
    seats(0) + seats(1),
    pb.top("season", 2, conference=0) + pb.top("season", 2, conference=1),
    pb.top_of_each_group("season", 2) + pb.wild_cards("season", 2, after=2),
])
def test_seats_that_cannot_overlap_may(sources):
    t = pb.draft_phase(event(playoff=sources), "playoff", early=True)
    got = ids(pb.fill_phase(play(t, "season", random.Random(3)), "playoff", ties="seed"), "playoff")
    assert len(set(got)) == len(got) and all(pid > 0 for pid in got)


@pytest.mark.parametrize("make, why", [
    (lambda: SlotRef("season", 1, 0, conference=0), "not both"),
    (lambda: SlotRef("season", 1, 0, after=1), "not both"),
    (lambda: SlotRef("season", 1, nth=1, after=1), "not both"),
    (lambda: SlotRef("season", 1, after=-1), "after must be"),
    (lambda: SlotRef("season", 1, conference=-1), "conference must be"),
])
def test_references_that_make_no_sense(make, why):
    with pytest.raises(pb.ValidationError, match=why):
        make()


@pytest.mark.parametrize("sources, why", [
    (pb.top("season", 2, conference=2), "no conference 2"),
    (pb.top("season", 9, conference=0), "only 8"),
    (pb.wild_cards("season", 7, conference=0), "only 6"),
    (pb.best_of_place("season", 1, 3, conference=0), "2 of"),
])
def test_places_that_are_not_there(sources, why):
    t = play(event(playoff=sources), "season")
    with pytest.raises(pb.ValidationError, match=why):
        pb.draft_phase(t, "playoff")
