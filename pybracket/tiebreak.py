"""Matches played only to separate players who finished level."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

from .advancement.engine import settle_initial
from .advancement.queries import is_complete
from .errors import BracketStateError, ValidationError
from .events import record
from .formats.base import make_match
from .formats.league import division_standings, league_divisions
from .formats.round_robin import circle_method_rounds
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import BracketSide, BracketState
from .models.match import TIEBREAK_SET
from .models.round import Round
from .models.standing import Standing
from .tiebreakers.standings import get_standings

__all__ = ["cancel_tiebreak", "guard_tiebreak", "play_tiebreak"]


def play_tiebreak(
    bracket: Bracket,
    participant_ids: Iterable[Any],
    *,
    best_of: int = 1,
    audit: Audit | None = None,
) -> Bracket:
    """Add matches between players who finished a round robin or league level.

    Each plays the others once, and the wins put them in order. The matches are reported like any
    other, but they count towards nothing else: records, points and run totals stay as they were,
    and nobody outside the tie moves. If they are still level, call this again.

    The table has to be complete, or ended early. Name everyone who is level (they share a rank in
    ``get_standings``), so nobody is passed over by matches they weren't in. Players level across
    two pools have no table in common: settle those with ``break_tie``.

    :func:`cancel_tiebreak` takes unplayed matches away again.
    """
    ids = list(participant_ids)
    if bracket.format not in ("round_robin", "league"):
        raise BracketStateError("Tiebreak matches are for a round robin or a league table.")
    if bracket.state is BracketState.DRAFT or not is_complete(bracket):
        raise BracketStateError("Finish or end this table first: nobody has tied until then.")
    if best_of < 1 or best_of % 2 == 0:
        raise ValidationError("A tiebreak needs an odd best_of, so that somebody wins it.")
    if len(ids) < 2 or not any(set(ids) == level for level in _level(bracket)):
        listed = [sorted(level, key=repr) for level in _level(bracket)]
        raise ValidationError(f"{ids!r} did not finish level. These did: {listed!r}.")

    b = copy.deepcopy(bracket)
    seed_of = {p.id: p.seed for p in b.participants}
    number = 1 + max((m.tiebreak_set or 0 for m in b.matches), default=0)
    last = max((r.number for r in b.rounds), default=0)
    next_id = max((m.id for m in b.matches), default=0) + 1
    added: list[int] = []
    pairings = circle_method_rounds(sorted(ids, key=lambda pid: seed_of[pid]))
    for i, pairs in enumerate(pairings, start=1):
        in_round: list[int] = []
        for one, other in pairs:
            if one is None or other is None:
                continue
            metadata: dict[str, Any] = {TIEBREAK_SET: number}
            if b.format == "league":
                metadata |= {"matchweek": last + i, "home_id": one, "away_id": other}
            m = make_match(next_id, last + i, BracketSide.WINNERS, one, other, metadata)
            m.best_of = best_of
            b.matches.append(m)
            in_round.append(m.id)
            next_id += 1
        name = "Tiebreak" if len(pairings) == 1 else f"Tiebreak Round {i}"
        b.rounds.append(Round(last + i, BracketSide.WINNERS, in_round, name,
                              best_of if best_of > 1 else None))
        added += in_round
    if "ended" in b.config:
        b.config["ended"].setdefault("tiebreaks", []).append(number)
    settle_initial(b)
    record(b, "play_tiebreak", data={"participants": ids, "matches": added}, audit=audit)
    return b


def cancel_tiebreak(bracket: Bracket, *, audit: Audit | None = None) -> Bracket:
    """Take away the latest tiebreak matches. Unwind any already played first."""
    number = max((m.tiebreak_set or 0 for m in bracket.matches), default=0)
    if not number:
        raise BracketStateError("This bracket has no tiebreak matches to cancel.")
    gone = {m.id for m in bracket.matches if m.tiebreak_set == number}
    if played := [
        m.id for m in bracket.matches if m.id in gone and (m.games or m.advancement_type)
    ]:
        raise BracketStateError(f"Tiebreak matches {played} have results: unwind those first.")
    b = copy.deepcopy(bracket)
    b.matches = [m for m in b.matches if m.id not in gone]
    b.rounds = [r for r in b.rounds if not gone.intersection(r.match_ids)]
    ended = b.config.get("ended", {})
    if number in ended.get("tiebreaks", ()):
        ended["tiebreaks"].remove(number)
        if not ended["tiebreaks"]:
            del ended["tiebreaks"]
    settle_initial(b)
    record(b, "cancel_tiebreak", data={"matches": sorted(gone)}, audit=audit)
    return b


def guard_tiebreak(bracket: Bracket) -> None:
    """Refuse to change a schedule whose finishing order is being, or was, played off."""
    if any(m.tiebreak_set for m in bracket.matches):
        raise BracketStateError(
            "This table has tiebreak matches, so its schedule is closed. cancel_tiebreak() first."
        )


def _level(bracket: Bracket) -> list[set[Any]]:
    """Every set of players sharing a rank, in the whole table and in each division."""
    tables: list[list[Standing]] = [get_standings(bracket)]
    if bracket.format == "league":
        count = len(league_divisions(bracket))
        tables += [division_standings(bracket, d) for d in range(count) if count > 1]
    out: list[set[Any]] = []
    for table in tables:
        by_rank: dict[int, set[Any]] = {}
        for s in table:
            if not s.withdrawn:
                by_rank.setdefault(s.rank, set()).add(s.participant_id)
        out += [ids for ids in by_rank.values() if len(ids) > 1 and ids not in out]
    return out
