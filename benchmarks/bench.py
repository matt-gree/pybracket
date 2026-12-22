"""Time the public operations on realistic and worst-case boards.

    python -m benchmarks.bench            # print a table
    python -m benchmarks.bench --json F   # also save it, to compare two checkouts

Each row is the best of several runs, in milliseconds. "request" is what one Rio Web write costs
in the library: load the stored JSON, report a result, check the invariants, work out the changed
rows, and dump the JSON again.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from collections.abc import Callable
from typing import Any

import pybracket as pb


def players(n: int) -> list[pb.Participant]:
    return [pb.Participant(id=i, seed=i, name=f"Player {i}") for i in range(1, n + 1)]


def best_ms(fn: Callable[[], Any], budget: float = 0.25) -> float:
    best, spent, runs = float("inf"), 0.0, 0
    while runs < 3 or (spent < budget and runs < 200):
        start = time.perf_counter()
        fn()
        took = time.perf_counter() - start
        best, spent, runs = min(best, took), spent + took, runs + 1
        if spent > 4 * budget and runs >= 1:
            break
    return best * 1000


def play(b: pb.Bracket, fraction: float = 1.0, seed: int = 7) -> pb.Bracket:
    """Play about ``fraction`` of the board with random winners and run stats."""
    rng = random.Random(seed)
    target = int(len(b.matches) * fraction)
    if b.format == "swiss":
        target = 10**9
    done = 0
    while done < target and not pb.is_complete(b):
        ready = pb.get_ready_matches(b)
        if not ready:
            b = pb.advance_swiss_round(b)
            continue
        for m in ready:
            if done >= target:
                break
            winner = rng.choice((m.participant1_id, m.participant2_id))
            stats = {"runs": (rng.randint(0, 9), rng.randint(0, 9))}
            b = pb.report_result(b, m.id, winner, stats=stats)
            done += 1
    return b


def boards() -> dict[str, pb.Bracket]:
    return {
        "single_elim/256": play(pb.generate_single_elim(players(256)), 0.5),
        "double_elim/16": play(pb.generate_double_elim(players(16)), 0.5),
        "double_elim/256": play(pb.generate_double_elim(players(256)), 0.5),
        "round_robin/16": play(pb.generate_round_robin(players(16)), 0.5),
        "round_robin/64": play(pb.generate_round_robin(players(64)), 0.5),
        "league/20x2": play(pb.generate_league(players(20), double=True), 0.5),
    }


def request(payload: str) -> str:
    old = pb.bracket_from_json(payload)
    m = pb.get_ready_matches(old)[0]
    new = pb.report_result(old, m.id, m.participant1_id)
    pb.check_invariants(new)
    pb.bracket_changes(old, new)
    return pb.bracket_to_json(new, include_events=False)


def one_by_one(b: pb.Bracket, log: list[pb.Event]) -> pb.Bracket:
    for e in log:
        b = pb.report_result(b, e.target, e.data["winner_id"])
    return b


def swiss_at(n: int, rounds: int, method: pb.PairingMethod) -> pb.Bracket:
    """A Swiss event with ``rounds - 1`` rounds played, ready for its last pairing."""
    b = pb.generate_swiss(players(n), rounds=rounds, pairing_method=method)
    rng = random.Random(3)
    while True:
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, rng.choice((m.participant1_id, m.participant2_id)))
        if max(r.number for r in b.rounds) >= rounds - 1:
            return b
        b = pb.advance_swiss_round(b)


def run() -> dict[str, float]:
    out: dict[str, float] = {}

    def row(name: str, fn: Callable[[], Any]) -> None:
        out[name] = best_ms(fn)
        print(f"{name:<44}{out[name]:>12.3f}")

    for name, b in boards().items():
        m = pb.get_ready_matches(b)[0]
        done = next(x for x in reversed(b.matches) if x.advancement_type is not None and x.loser_id)
        new = pb.report_result(b, m.id, m.participant1_id)
        payload = pb.bracket_to_json(b, include_events=False)
        full = pb.bracket_to_json(b)
        row(f"request {name}", lambda p=payload: request(p))
        row(f"report_result {name}", lambda b=b, m=m: pb.report_result(b, m.id, m.participant1_id))
        row(f"unwind_result {name}", lambda b=b, d=done: pb.unwind_result(b, d.id))
        row(f"check_invariants {name}", lambda b=new: pb.check_invariants(b))
        row(f"bracket_changes {name}", lambda b=b, n=new: pb.bracket_changes(b, n))
        row(f"to_json {name}", lambda b=b: pb.bracket_to_json(b, include_events=False))
        row(f"from_json {name}", lambda p=payload: pb.bracket_from_json(p))
        row(f"from_json+events {name}", lambda p=full: pb.bracket_from_json(p))
        row(f"standings {name}", lambda b=b: pb.get_standings(b))
        row(f"placements {name}", lambda b=b: pb.get_placements(b))

    for n in (16, 64, 256):
        row(f"generate single_elim/{n}", lambda n=n: pb.generate_single_elim(players(n)))
        row(f"generate double_elim/{n}", lambda n=n: pb.generate_double_elim(players(n)))
    for n in (16, 64):
        row(f"generate round_robin/{n}", lambda n=n: pb.generate_round_robin(players(n)))
        row(f"generate league/{n}x2", lambda n=n: pb.generate_league(players(n), double=True))

    for n in (16, 32, 64):
        rr = pb.generate_round_robin(players(n), tiebreakers=[pb.MiniLeagueTiebreaker()])
        row(f"standings mini_league all-tied/{n}", lambda b=rr: pb.get_standings(b))

    for n, rounds in ((16, 5), (64, 7), (256, 9), (16, 13), (24, 20), (32, 28), (64, 40)):
        for method in (pb.PairingMethod.DUTCH, pb.PairingMethod.MONRAD):
            b = swiss_at(n, rounds, method)
            row(f"advance_swiss {method.value} {n}p r{rounds}", lambda b=b: pb.advance_swiss_round(b))

    for n in (16, 64):
        rr = pb.generate_round_robin(players(n))
        gone, _ = pb.withdraw(rr, 1, pb.WithdrawalPolicy.FORFEIT_REMAINING)
        row(f"withdraw round_robin/{n}",
            lambda b=rr: pb.withdraw(b, 1, pb.WithdrawalPolicy.FORFEIT_REMAINING))
        row(f"reinstate round_robin/{n}", lambda b=gone: pb.reinstate(b, 1))

    if hasattr(pb, "play_out"):
        for name, b in {
            "double_elim/16": pb.generate_double_elim(players(16)),
            "round_robin/64": pb.generate_round_robin(players(64)),
            "swiss/32": pb.generate_swiss(players(32)),
        }.items():
            row(f"play_out {name}", lambda b=b: pb.play_out(b))
            row(f"render {name}", lambda b=b: pb.render(b))

    for name, gen in (("single_elim/256", pb.generate_single_elim),
                      ("double_elim/256", pb.generate_double_elim),
                      ("round_robin/32", pb.generate_round_robin)):
        n = int(name.split("/")[1])
        start = gen(players(n))
        log = [e for e in play(start).events if e.op == "report_result"]
        row(f"replay one by one {name}", lambda b=start, log=log: one_by_one(b, log))
        if hasattr(pb, "report_results"):
            row(f"replay as a batch {name}", lambda b=start, log=log: pb.report_results(
                b, [pb.MatchResult(e.target, e.data["winner_id"]) for e in log]))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json")
    args = ap.parse_args()
    result = run()
    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, indent=1)
