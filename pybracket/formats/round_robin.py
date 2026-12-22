from __future__ import annotations

import copy
from typing import Any

from ..advancement.engine import settle_initial
from ..errors import ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import BracketSide, BracketState
from ..models.match import Match
from ..models.participant import Participant
from ..models.points import PointsSystem
from ..models.round import Round
from ..naming.round_names import round_robin_round_name
from ..tiebreakers.base import Tiebreaker
from ..tiebreakers.standings import serialize_tiebreakers
from ..utils.validation import validate_participants
from .base import IdGen, make_match

__all__ = ["generate_round_robin", "circle_method_rounds"]


def circle_method_rounds(participant_ids: list[Any]) -> list[list[tuple[Any, Any]]]:
    """Round-robin pairings via the circle method. Odd fields rotate a bye through everyone."""
    players: list[Any] = list(participant_ids)
    if len(players) % 2 == 1:
        players.append(None)  # bye marker
    n = len(players)
    half = n // 2
    rounds: list[list[tuple[Any, Any]]] = []
    for _ in range(n - 1):
        pairings = [(players[i], players[n - 1 - i]) for i in range(half)]
        rounds.append(pairings)
        # Rotate everyone except the first fixed player.
        players = [players[0], players[-1], *players[1:-1]]
    return rounds


def generate_round_robin(
    participants: list[Participant],
    tiebreakers: list[Tiebreaker] | None = None,
    points: PointsSystem | None = None,
    times: int = 1,
    state: BracketState | str = BracketState.PUBLISHED,
    pool_index: int | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Generate a fully-scheduled round-robin bracket (all pairings created up front).

    With a ``points`` system, standings rank by points and ``report_draw`` is permitted;
    without one, ranking is by record and draws are refused.

    ``times`` repeats the full cycle (Challonge's "Round Robin 2x/3x"): every pair meets
    ``times`` times, with round numbers continuing across cycles. Even-numbered cycles flip
    each pairing's orientation, for callers who read ``participant1_id`` as the home side.
    """
    validate_participants(participants)
    if times < 1:
        raise ValidationError(f"times must be >= 1, got {times}.")
    id_gen = IdGen()
    base = circle_method_rounds([p.id for p in participants])
    pairings_by_round = [
        [
            (b, a) if cycle % 2 == 1 and a is not None and b is not None else (a, b)
            for a, b in pairings
        ]
        for cycle in range(times)
        for pairings in base
    ]

    matches: list[Match] = []
    rounds: list[Round] = []
    total_rounds = len(pairings_by_round)
    for r_index, pairings in enumerate(pairings_by_round):
        match_ids: list[int] = []
        for a, b in pairings:
            if a is None and b is None:
                continue
            m = make_match(
                id_gen(),
                r_index + 1,
                BracketSide.WINNERS,
                participant1_id=a,
                participant2_id=b,
            )
            matches.append(m)
            match_ids.append(m.id)
        name = round_robin_round_name(r_index + 1, total_rounds)
        rounds.append(
            Round(
                number=r_index + 1,
                bracket_side=BracketSide.WINNERS,
                match_ids=match_ids,
                name=name,
            )
        )

    config: dict[str, Any] = {}
    if tiebreakers is not None:
        config["tiebreakers"] = serialize_tiebreakers(tiebreakers)
    if points is not None:
        config["points_system"] = points
    if times != 1:
        config["times"] = times
    if pool_index is not None:
        config["pool_index"] = pool_index

    bracket = Bracket(
        format="round_robin",
        state=BracketState.coerce(state),
        participants=copy.deepcopy(list(participants)),
        matches=matches,
        rounds=rounds,
        config=config,
    )
    settle_initial(bracket)
    record(bracket, "generate_round_robin", audit=audit)
    return bracket
