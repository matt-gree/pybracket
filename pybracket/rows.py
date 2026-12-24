"""A bracket as flat rows, one per match, for a database table or an API response.

The saved board (``bracket_to_dict``) stays the truth and is free to change shape inside. These
columns are the stable view of it, so a query like "which open matches is this player in" needs
neither the board nor this library.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .errors import ValidationError
from .models.bracket import Bracket
from .models.tournament import Tournament

__all__ = ["MatchRow", "match_rows"]


@dataclass(frozen=True)
class MatchRow:
    """One match, in plain values (enums as their strings). Columns are only ever added."""

    phase: str | None  # the tournament phase and group; None for a bracket on its own
    group: int | None
    match_id: int  # unique within its bracket, so the key is (phase, group, match_id)
    side: str  # "winners", "losers" or "grand_final"
    round_number: int
    round_name: str
    status: str  # "ready" is the one that can be played now
    participant1_id: Any | None
    participant2_id: Any | None
    winner_id: Any | None
    loser_id: Any | None
    advancement_type: str | None  # how it was settled: "result", "forfeit", "draw", ...
    best_of: int
    games_won1: int  # the series score so far, when reported game by game
    games_won2: int
    modes_left: tuple[Any, ...]  # planned modes still to play, next first
    next_winner_match_id: int | None
    next_loser_match_id: int | None
    decided_in: str | None = None  # how it was won, as reported ("extra innings")


def match_rows(
    what: Bracket | Tournament,
    match_ids: Iterable[int] | None = None,
    *,
    phase: str | None = None,
    group: int | None = None,
) -> list[MatchRow]:
    """Flat rows for every match of a bracket or a tournament, in board order.

    After an operation, ``match_ids`` picks the rows to write::

        ch = pb.bracket_changes(old, new)
        moved = None if ch.rounds_changed else ch.matches_added + ch.matches_changed
        upsert(pb.match_rows(new, moved))
        delete(ch.matches_removed)

    A changed round list means every row: a new round can rename the others.

    ``dataclasses.asdict(row)`` turns one into a dict. ``phase`` and ``group`` label the rows of
    a tournament's bracket when it is passed on its own, as with ``tournament_changes``.
    """
    if isinstance(what, Tournament):
        if match_ids is not None:
            raise ValidationError(
                "Match ids repeat across a tournament's brackets: pass one bracket with its "
                "phase= and group= to pick matches by id."
            )
        return [
            row
            for p in what.phases
            for i, bracket in enumerate(p.brackets)
            for row in match_rows(bracket, phase=p.id, group=i)
        ]
    wanted = None if match_ids is None else set(match_ids)
    names = {mid: r.name for r in what.rounds for mid in r.match_ids}
    rows = []
    for m in what.matches:
        if wanted is not None and m.id not in wanted:
            continue
        won1, won2 = m.series_score if m.games else (0, 0)
        rows.append(
            MatchRow(
                phase=phase,
                group=group,
                match_id=m.id,
                side=m.bracket_side.value,
                round_number=m.round_number,
                round_name=names.get(m.id, f"Round {m.round_number}"),
                status=m.status.value,
                participant1_id=m.participant1_id,
                participant2_id=m.participant2_id,
                winner_id=m.winner_id,
                loser_id=m.loser_id,
                advancement_type=m.advancement_type.value if m.advancement_type else None,
                best_of=m.best_of,
                games_won1=won1,
                games_won2=won2,
                modes_left=tuple(m.modes_left),
                next_winner_match_id=m.next_winner_match_id,
                next_loser_match_id=m.next_loser_match_id,
                decided_in=m.how_decided if m.winner_id is not None else None,
            )
        )
    return rows
