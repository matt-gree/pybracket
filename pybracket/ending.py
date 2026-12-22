"""Ending a bracket that won't be finished, and taking that back."""

from __future__ import annotations

import copy
from typing import Any

from .advancement.placement import still_in
from .advancement.queries import get_winner, is_complete
from .errors import BracketStateError, InvalidResultError
from .events import record
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import OPEN_STATUSES, STANDINGS_FORMATS, BracketState, MatchStatus

__all__ = ["end_bracket", "resume_bracket"]


def end_bracket(
    bracket: Bracket, winner_id: Any | None = None, *, audit: Audit | None = None
) -> Bracket:
    """End a bracket with matches still to play. Every result already in stands.

    The open matches are closed (``NOT_NEEDED``) and the bracket is ``COMPLETE``, so placements,
    standings and a tournament's next phase all work. Nobody is credited for a match that wasn't
    played: a round robin, league or Swiss is ranked on the table as it stands.

    An elimination has no winner unless its final was played: ``get_winner`` is ``None`` and
    everyone still in shares the top placement. Pass ``winner_id`` to name one of them instead.

    A series under way doesn't count, though its games stay on the match. Call
    :func:`~pybracket.end_series` on it first if it should. :func:`resume_bracket` undoes this.
    """
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError("A DRAFT bracket hasn't started, so there is nothing to end.")
    if "ended" in bracket.config:
        raise BracketStateError("This bracket was already ended early.")
    if is_complete(bracket):
        raise BracketStateError("This bracket is already complete.")

    b = copy.deepcopy(bracket)
    still_open = [m for m in b.matches if m.status in OPEN_STATUSES]
    b.config["ended"] = {
        "winner_id": None,
        "open": [[m.id, m.status.value] for m in still_open],
        "withdrawn": [p.id for p in b.participants if p.withdrawn],
    }
    for m in still_open:
        m.status = MatchStatus.NOT_NEEDED
    b.state = BracketState.COMPLETE
    if winner_id is not None:
        _require_nameable(b, winner_id)
        b.config["ended"]["winner_id"] = winner_id
    winner = get_winner(b)
    record(
        b,
        "end_bracket",
        data={
            "winner_id": winner.id if winner is not None else None,
            "unplayed": [m.id for m in still_open],
        },
        audit=audit,
    )
    return b


def _require_nameable(b: Bracket, winner_id: Any) -> None:
    if b.format in STANDINGS_FORMATS:
        raise InvalidResultError(f"A {b.format} is won on its table, so winner_id can't be named.")
    if b.config.get("truncated_to"):
        raise InvalidResultError("This bracket sends several players through, not one winner.")
    champion = get_winner(b)
    if champion is not None:
        raise InvalidResultError(f"The final was already played, and {champion.id!r} won it.")
    alive = still_in(b)
    if winner_id not in alive:
        raise InvalidResultError(f"{winner_id!r} is not still in this bracket; {alive!r} are.")


def resume_bracket(bracket: Bracket, *, audit: Audit | None = None) -> Bracket:
    """Undo :func:`end_bracket`: the board is exactly as it was, ready to play on.

    Also the way to change an outcome in a bracket that was ended early: resume it, make the
    correction, and end it again.
    """
    ended = bracket.config.get("ended")
    if ended is None:
        raise BracketStateError("This bracket was not ended early, so it can't be resumed.")
    b = copy.deepcopy(bracket)
    del b.config["ended"]
    by_id = {m.id: m for m in b.matches}
    left = {p.id for p in b.participants if p.withdrawn} - set(ended["withdrawn"])
    for mid, status in ended["open"]:
        m = by_id[mid]
        m.status = MatchStatus(status)
        if gone := left & {m.participant1_id, m.participant2_id}:
            raise BracketStateError(
                f"{gone.pop()!r} withdrew after this bracket was ended, and still had match {mid} "
                "to play. reinstate() them, resume, then withdraw them again."
            )
    b.state = BracketState.COMPLETE if is_complete(b) else BracketState.PUBLISHED
    record(b, "resume_bracket", audit=audit)
    return b
