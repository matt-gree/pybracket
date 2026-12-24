"""Ending a bracket that won't be finished, and taking that back."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

from .advancement.placement import still_in
from .advancement.queries import get_winner, is_complete
from .errors import BracketStateError, InvalidResultError, ParticipantNotFoundError
from .events import record
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import (
    OPEN_STATUSES,
    REAL_RESULTS,
    STANDINGS_FORMATS,
    AdvancementType,
    BracketState,
    MatchStatus,
    SettlePolicy,
)
from .models.match import Match
from .models.standing import Standing
from .tiebreakers.standings import get_standings

__all__ = ["end_bracket", "ending_options", "find_no_shows", "resume_bracket"]


def end_bracket(
    bracket: Bracket,
    winner_id: Any | None = None,
    *,
    settle: SettlePolicy | str = SettlePolicy.TOTAL,
    no_shows: Iterable[Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """End a bracket with matches still to play. Every result already in stands.

    The open matches are closed (``NOT_NEEDED``) and the bracket is ``COMPLETE``, so placements,
    standings and a tournament's next phase all work.

    **A round robin, league or Swiss** is ranked on its table. ``settle`` says how to compare
    players who played different numbers of matches: see :class:`~pybracket.SettlePolicy`, and
    :func:`ending_options` for the table each choice gives. ``no_shows`` always rank last. Left
    out, they are worked out as :func:`find_no_shows` describes, except under ``"total"``, where a
    short record already ranks itself. Pass a list to decide for yourself (``[]`` for nobody).
    A table that is complete but uneven, because somebody withdrew, can be settled this way too.

    **An elimination** has no winner unless its final was played: ``get_winner`` is ``None`` and
    everyone still in shares the top placement. Pass ``winner_id`` to name one of them instead.

    A series under way doesn't count, though its games stay on the match. Call
    :func:`~pybracket.end_series` on it first if it should. :func:`resume_bracket` undoes this.
    """
    policy = SettlePolicy.coerce(settle)
    settling = policy is not SettlePolicy.TOTAL or no_shows is not None
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError("A DRAFT bracket hasn't started, so there is nothing to end.")
    if "ended" in bracket.config:
        raise BracketStateError("This bracket was already ended early.")
    if settling and bracket.format not in STANDINGS_FORMATS:
        raise InvalidResultError(
            f"settle and no_shows rank a table, and a {bracket.format} has none."
        )
    if is_complete(bracket) and not settling:
        raise BracketStateError("This bracket is already complete.")

    b = copy.deepcopy(bracket)
    absent = _no_shows(b, policy, no_shows)
    still_open = [m for m in b.matches if m.status in OPEN_STATUSES]
    b.config["ended"] = {
        "winner_id": None,
        "settle": policy.value,
        "no_shows": absent,
        "open": [[m.id, m.status.value] for m in still_open],
        "withdrawn": [p.id for p in b.participants if p.withdrawn],
    }
    for m in still_open:
        m.status = MatchStatus.NOT_NEEDED
        if policy is SettlePolicy.FORFEIT_NO_SHOWS:
            _forfeit(m, absent)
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
            "settle": policy.value,
            "no_shows": absent,
            "unplayed": [m.id for m in still_open],
        },
        audit=audit,
    )
    return b


def find_no_shows(bracket: Bracket) -> list[Any]:
    """Who left most of a table's matches unplayed, in seed order.

    That is anyone who played less than half as much of their schedule as the player who got
    through the most of theirs. In a table where someone finished, it is FIDE's rule for chess
    round robins: under half your matches and you don't count. When everyone was cut short
    together, nobody is singled out.

    It only sees who played less, not whose fault it was. A forfeit counts as played by its winner.
    """
    played = dict.fromkeys((p.id for p in bracket.participants), 0)
    scheduled = dict(played)
    for m in bracket.matches:
        sides = (m.participant1_id, m.participant2_id)
        if None in sides or m.tiebreak_set is not None:
            continue
        for pid in sides:
            scheduled[pid] += 1
            if m.advancement_type in (AdvancementType.RESULT, AdvancementType.DRAW) or (
                m.advancement_type in REAL_RESULTS and m.winner_id == pid
            ):
                played[pid] += 1
    share = {pid: played[pid] / n for pid, n in scheduled.items() if n}
    most = max(share.values(), default=0.0)
    ordered = sorted(bracket.participants, key=lambda p: p.seed)
    return [p.id for p in ordered if p.id in share and share[p.id] * 2 < most]


def ending_options(
    bracket: Bracket, no_shows: Iterable[Any] | None = None
) -> dict[SettlePolicy, list[Standing]]:
    """The table each :class:`~pybracket.SettlePolicy` would give if the bracket ended now.

    For showing an organizer who goes through under each rule. Nothing is changed.
    """
    listed = None if no_shows is None else list(no_shows)
    out: dict[SettlePolicy, list[Standing]] = {}
    for policy in SettlePolicy:
        # An empty list, not None: that is what lets a complete table be settled on its totals.
        absent = [] if listed is None and policy is SettlePolicy.TOTAL else listed
        out[policy] = get_standings(end_bracket(bracket, settle=policy, no_shows=absent))
    return out


def _no_shows(b: Bracket, policy: SettlePolicy, given: Iterable[Any] | None) -> list[Any]:
    if given is None:
        return [] if policy is SettlePolicy.TOTAL else find_no_shows(b)
    listed = set(given)
    if unknown := listed - {p.id for p in b.participants}:
        raise ParticipantNotFoundError(
            f"no_shows {sorted(unknown, key=repr)} are not in this bracket.",
            participant_ids=sorted(unknown, key=repr),
        )
    return [p.id for p in sorted(b.participants, key=lambda p: p.seed) if p.id in listed]


def _forfeit(m: Match, absent: list[Any]) -> None:
    """Give an unplayed match to whoever was there. With both sides absent, nobody gets it."""
    here = [pid for pid in (m.participant1_id, m.participant2_id) if pid not in absent]
    if len(here) != 1 or here[0] is None or None in (m.participant1_id, m.participant2_id):
        return
    m.winner_id = here[0]
    m.loser_id = m.participant2_id if m.participant1_id == here[0] else m.participant1_id
    m.advancement_type = AdvancementType.FORFEIT
    m.status = MatchStatus.COMPLETED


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
    if ended.get("tiebreaks"):
        raise BracketStateError(
            "Tiebreak matches were added after this bracket was ended. cancel_tiebreak() first."
        )
    b = copy.deepcopy(bracket)
    del b.config["ended"]
    by_id = {m.id: m for m in b.matches}
    left = {p.id for p in b.participants if p.withdrawn} - set(ended["withdrawn"])
    for mid, status in ended["open"]:
        m = by_id[mid]
        m.status = MatchStatus(status)
        m.winner_id = m.loser_id = m.advancement_type = None  # forfeited by the ending, maybe
        if gone := left & {m.participant1_id, m.participant2_id}:
            raise BracketStateError(
                f"{gone.pop()!r} withdrew after this bracket was ended, and still had match {mid} "
                "to play. reinstate() them, resume, then withdraw them again."
            )
    b.state = BracketState.COMPLETE if is_complete(b) else BracketState.PUBLISHED
    record(b, "resume_bracket", audit=audit)
    return b
