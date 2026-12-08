"""Write the golden payloads in tests/fixtures/v<SCHEMA_VERSION>/. Run by hand, never by pytest.

    python -m tests.fixtures.make_golden

A golden payload is a stored bracket frozen in time: what a caller's database holds. The test
suite never regenerates them; it only loads them (tests/test_storage_contract.py). So a change to
the serialized shape that would break a stored row fails a test, instead of failing in production.

Regenerate only for a purely additive change, and then only the current version's directory.
When ``SCHEMA_VERSION`` is bumped, keep the old directory as it is (it is what the migration has
to read) and write the new one beside it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pybracket as pb
from pybracket import (
    Audit,
    CrossDivision,
    Participant,
    PhaseSpec,
    PointsSystem,
    Qualification,
    Series,
    WithdrawalPolicy,
)
from pybracket.models import Bracket, Match

OUT = Path(__file__).parent / f"v{pb.SCHEMA_VERSION}"


def _players(n: int) -> list[Participant]:
    return [Participant(id=i, seed=i, name=f"P{i}") for i in range(1, n + 1)]


def _favourite(m: Match) -> Any:
    """The better seed wins (lower id here), so every payload is the same on every run."""
    a, b = m.participant1_id, m.participant2_id
    return a if b is None or (a is not None and a < b) else b


def _report(b: Bracket, m: Match, n: int) -> Bracket:
    w = _favourite(m)
    other = m.participant2_id if w == m.participant1_id else m.participant1_id
    return pb.report_result(
        b,
        m.id,
        w,
        stats={"runs": {w: 5 + n % 3, other: n % 4}, "era": {w: 2.25, other: 4.5}},
        metadata={"game_id": 1000 + n},
        audit=Audit(by="to-1", at=1_700_000_000 + n, note={"source": "golden"}),
    )


def _play(b: Bracket, limit: int | None = None) -> Bracket:
    n = 0
    while (ready := pb.get_ready_matches(b)) and (limit is None or n < limit):
        b = _report(b, ready[0], n)
        n += 1
    return b


def single_elim() -> Bracket:
    b = pb.generate_single_elim(_players(6), third_place_match=True)
    b = pb.set_best_of(b, 3)
    m = pb.get_ready_matches(b)[0]
    b = pb.report_game(b, m.id, m.participant1_id, stats={"runs": {m.participant1_id: 3}})
    b = pb.report_game(b, m.id, m.participant2_id, metadata={"stage": "bf"})
    b = pb.report_game(b, m.id, m.participant1_id)
    return _play(b, 2)


def double_elim() -> Bracket:
    return _play(pb.generate_double_elim(_players(4)))


def round_robin() -> Bracket:
    b = pb.generate_round_robin(_players(5), points=PointsSystem(win=3, draw=1, loss=0))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_draw(b, m.id)
    return _play(b, 4)


def swiss() -> Bracket:
    b = pb.generate_swiss(_players(8), rounds=3)
    b = _play(b)
    b = pb.advance_swiss_round(b)
    return _play(b, 2)


def gauntlet() -> Bracket:
    return _play(pb.generate_gauntlet(_players(5), style="single"), 2)


def league() -> Bracket:
    b = pb.generate_league(
        _players(8),
        divisions=2,
        points=PointsSystem(win=2, draw=1, loss=0),
        cross_division=CrossDivision(pairing="round_robin"),
    )
    b = _play(b, 6)
    b, _ = pb.withdraw(b, 8, WithdrawalPolicy.EXPUNGE, audit=Audit(by="to-1"))
    b, _ = pb.withdraw(b, 7, WithdrawalPolicy.FORFEIT_REMAINING)
    return b


def triple_play() -> Bracket:
    """Two sides of three, each player against everyone on the other side; one play-all-9 night."""
    b = pb.generate_league(
        _players(6),
        divisions=[[1, 2, 3], [4, 5, 6]],
        intra_division=False,
        cross_division=CrossDivision(pairing="round_robin"),
    )
    b = pb.set_best_of(b, Series(best_of=3, play_all=True, games=["day", "night", "day"]))
    m = pb.get_ready_matches(b)[0]
    for winner in (m.participant1_id, m.participant1_id, m.participant2_id):
        b = pb.report_game(b, m.id, winner)
    return b


def uuid_ids() -> Bracket:
    ps = [
        Participant(id=UUID(int=i), seed=i, name=f"U{i}", stats={"elo": 1500 - i})
        for i in range(1, 5)
    ]
    return _play(pb.generate_single_elim(ps), 1)


def tournament() -> pb.Tournament:
    t = pb.generate_tournament(
        _players(8),
        phases=[
            PhaseSpec("pools", "round_robin", groups=2),
            PhaseSpec(
                "playoffs",
                "single_elim",
                entrants=Qualification(sources=pb.top_of_each_group("pools", 2)),
            ),
        ],
    )
    pools = next(p for p in t.phases if p.id == "pools")
    pools.brackets = [_play(b) for b in pools.brackets]
    t = pb.advance_phase(t, "playoffs")
    playoffs = next(p for p in t.phases if p.id == "playoffs")
    playoffs.brackets = [_play(b, 1) for b in playoffs.brackets]
    return t


BRACKETS = {
    "single_elim": single_elim,
    "double_elim": double_elim,
    "round_robin": round_robin,
    "swiss": swiss,
    "gauntlet": gauntlet,
    "league": league,
    "triple_play": triple_play,
    "uuid_ids": uuid_ids,
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, build in BRACKETS.items():
        text = pb.bracket_to_json(build())
        (OUT / f"{name}.json").write_text(json.dumps(json.loads(text), indent=1) + "\n")
    text = pb.tournament_to_json(tournament())
    (OUT / "tournament.json").write_text(json.dumps(json.loads(text), indent=1) + "\n")


if __name__ == "__main__":
    main()
