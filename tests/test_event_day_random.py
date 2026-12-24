"""Random event days: pools finish in any order while the bracket they feed is already going."""

from __future__ import annotations

import random

import pybracket as pb
from hypothesis import given, settings
from hypothesis import strategies as st
from pybracket import PhaseSpec, Qualification

from tests.helpers import make_participants

_CUTS = ["single_elim", "double_elim", "round_robin", "swiss", "gauntlet"]


def _event(rng: random.Random) -> pb.Tournament:
    groups = rng.choice([1, 2, 3, 4])
    n = groups * rng.choice([3, 4, 5]) + rng.randrange(groups)
    take = pb.top_of_each_group("pools", 2)
    if groups > 1 and rng.random() < 0.4:
        take += pb.best_of_place("pools", 3, rng.randint(1, groups))
    fmt = rng.choice(_CUTS)
    config = {"swiss": {"rounds": 2}, "gauntlet": {"style": "single"}}.get(fmt, {})
    return pb.generate_tournament(make_participants(n), [
        PhaseSpec("pools", rng.choice(["round_robin", "league"]), groups=groups),
        PhaseSpec("cut", fmt, config=config, entrants=Qualification(take)),
    ])


def _report(b: pb.Bracket, rng: random.Random) -> pb.Bracket:
    ready = pb.get_ready_matches(b)
    if not ready:
        return b
    m = rng.choice(ready)
    if rng.random() < 0.05:
        return pb.report_double_forfeit(b, m.id)
    return pb.report_result(b, m.id, rng.choice([m.participant1_id, m.participant2_id]))


def _seated(t: pb.Tournament) -> dict[int, object]:
    """Seed -> player in the cut, for the seats somebody has."""
    return {
        p.seed: p.id for b in t.phases[1].brackets for p in b.participants
        if p.id not in b.config.get("awaiting", ())
    }


def _check(t: pb.Tournament) -> None:
    for phase in t.phases:
        for b in phase.brackets:
            pb.check_invariants(b)
            waiting = set(b.config.get("awaiting", ()))
            for m in pb.get_ready_matches(b):
                assert not waiting & {m.participant1_id, m.participant2_id}
    assert pb.tournament_to_dict(
        pb.tournament_from_json(pb.tournament_to_json(t))) == pb.tournament_to_dict(t)
    if all(p.brackets and all(map(pb.is_complete, p.brackets)) for p in t.phases):
        placed = [p.participant_id for p in pb.tournament_placements(t)]
        assert sorted(placed) == sorted(
            {p.id for ph in t.phases for b in ph.brackets for p in b.participants if p.id > 0})


@settings(max_examples=60, deadline=None)
@given(seed=st.integers(min_value=0, max_value=2**32 - 1))
def test_opening_early_ends_up_the_same(seed: int) -> None:
    rng = random.Random(seed)
    t = pb.advance_phase(_event(rng), "cut", early=True)
    ties = rng.choice(["seed", "refuse"])
    while any(not pb.is_complete(b) for b in t.phases[0].brackets):
        pools = t.phases[0].brackets
        g = rng.randrange(len(pools))
        pools[g] = _report(pools[g], rng)
        before = _seated(t)
        t = pb.fill_phase(t, "cut", ties=ties)
        assert before.items() <= _seated(t).items()  # nobody seated is ever moved
        cut = t.phases[1].brackets
        cut[0] = _report(cut[0], rng)
        _check(t)
    t = pb.fill_phase(t, "cut", ties="seed")
    assert "awaiting" not in t.phases[1].brackets[0].config
    whole = pb.advance_phase(pb.revert_phase(t, "cut"), "cut", ties="seed")
    if any(ref.nth for ref in t.phases[1].entrants.sources):
        # Which pool a best third comes from is only known at the end, so waiting can seat them better.
        assert set(_seated(t).values()) == set(_seated(whole).values())
    else:
        assert _seated(t) == _seated(whole)


@settings(max_examples=60, deadline=None)
@given(seed=st.integers(min_value=0, max_value=2**32 - 1))
def test_whatever_else_happens(seed: int) -> None:
    rng = random.Random(seed)
    t = _event(rng)
    fresh = 100
    for _ in range(60):
        before, phase = _seated(t), rng.choice([p for p in t.phases if p.brackets])
        g = rng.randrange(len(phase.brackets))
        b = phase.brackets[g]
        played = [m for m in b.matches if m.status is pb.MatchStatus.COMPLETED]
        held = pb.tournament_to_json(t)
        op = rng.choice([
            "play", "play", "play", "play", "open", "fill", "fill", "edit", "unwind", "leave",
            "enter", "end", "resume", "rule", "revert"])
        try:
            if op == "play":
                for _ in range(4):
                    b = _report(b, rng)
                new = pb.tournament_from_json(held)
                next(p for p in new.phases if p.id == phase.id).brackets[g] = b
            elif op == "open":
                new = pb.advance_phase(t, "cut", early=rng.random() < 0.8, ties="seed")
            elif op == "fill":
                new = pb.fill_phase(t, "cut", ties=rng.choice(["seed", "refuse"]))
                assert before.items() <= _seated(new).items()
            elif op == "edit" and played:
                m = rng.choice(played)
                winner = rng.choice([m.participant1_id, m.participant2_id])
                new = pb.edit_phase_result(t, phase.id, m.id, winner, group=g)
            elif op == "unwind" and played:
                new, _ = pb.unwind_phase_result(t, phase.id, rng.choice(played).id, group=g)
            elif op == "leave" and rng.random() < 0.5:
                who = rng.choice(t.participants).id
                new, _ = pb.withdraw_participant(t, who, rng.choice(["forfeit_remaining",
                                                                    "void_remaining"]))
            elif op == "enter" and rng.random() < 0.5:
                fresh += 1
                new = pb.enter_participant(
                    t, phase.id, pb.Participant(fresh, fresh, f"Late {fresh}"))
            elif op == "end" and rng.random() < 0.3:
                new = pb.end_phase(t, phase.id)
            elif op == "resume":
                new = pb.resume_phase(t, phase.id)
            elif op == "rule" and (level := pb.cutoff_ties(t, "cut")):
                order = list(rng.choice(level).participant_ids)
                rng.shuffle(order)
                new = pb.break_tie(t, "pools", order)
            elif op == "revert" and rng.random() < 0.2:
                new = pb.revert_phase(t, "cut")
            else:
                continue
        except pb.PybracketError:
            assert pb.tournament_to_json(t) == held
            continue
        assert pb.tournament_to_json(t) == held  # the input is never changed
        t = new
        _check(t)
