"""Generating a bracket takes its own copy of the participants it was given.

The caller keeps their ``Participant`` objects, and the library promises a bracket is changed only
by its operations. A shared object would let a later edit to the caller's list (a renamed player,
a refreshed rating in ``stats``) rewrite a bracket that has already been generated, and move its
standings where a tiebreaker reads those stats.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pybracket as pb
import pytest
from pybracket import Participant, PhaseSpec

from tests.helpers import make_participants

GENERATORS: dict[str, Callable[[list[Participant]], Any]] = {
    "single_elim": pb.generate_single_elim,
    "double_elim": pb.generate_double_elim,
    "round_robin": pb.generate_round_robin,
    "swiss": pb.generate_swiss,
    "league": pb.generate_league,
    "gauntlet_single": lambda ps: pb.generate_gauntlet(ps, "single"),
    "gauntlet_dual": lambda ps: pb.generate_gauntlet(ps, "dual"),
    "tournament": lambda ps: pb.generate_tournament(
        ps, phases=[PhaseSpec("main", "single_elim")]
    ),
}


@pytest.mark.parametrize("name", sorted(GENERATORS))
def test_editing_the_callers_participants_leaves_the_bracket_alone(name: str) -> None:
    players = make_participants(6, stats={i: {"rating": 1500.0} for i in range(1, 7)})
    built = GENERATORS[name](players)

    players[0].name = "Renamed"
    players[0].stats["rating"] = 9999.0

    first = next(p for p in built.participants if p.id == players[0].id)
    assert first.name == "P1"
    assert first.stats == {"rating": 1500.0}
