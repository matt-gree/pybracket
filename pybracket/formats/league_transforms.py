"""League options that can be layered on after ``generate_league``.

All but ``with_fixtures`` rebuild the whole season with one option changed, so they work only
before a result is in. That works because a league is fully determined by its config and
participants, and it is what makes the transforms composable. ``with_fixtures`` replaces the rest of
a season under way.
"""

from __future__ import annotations

import copy
from typing import Any

from ..advancement.engine import guard_ended, settle_initial
from ..errors import BracketStateError, ValidationError
from ..events import carry_history, record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.cross_division import CrossDivision
from ..models.enums import PLAYED_RESULTS
from ..models.points import PointsSystem
from .base import IdGen
from .league import (
    _build_week_matches,
    _matchweek_of,
    _rounds_for,
    _same_div,
    _validate_fixtures,
    league_divisions,
)
from .registry import rebuild

__all__ = [
    "with_home_away",
    "with_best_of",
    "with_points",
    "with_cross_division",
    "with_fixtures",
    "reject_manual",
]


def _rebuild_league(bracket: Bracket, **overrides: Any) -> Bracket:
    if bracket.format != "league":
        raise ValidationError(
            f"League transforms apply only to a league bracket, not {bracket.format}. "
            "generate_league() makes one."
        )
    guard_ended(bracket)
    if any(m.advancement_type in PLAYED_RESULTS for m in bracket.matches):
        raise BracketStateError("Cannot transform a league once results have been reported.")
    new = rebuild(bracket, bracket.participants, **overrides)
    # Rebuilt, not copied: without this every transform would silently erase the history.
    carry_history(new, bracket)
    return new


def reject_manual(bracket: Bracket, transform: str) -> None:
    """Transforms that *generate* fixtures have nothing to say about a TO-supplied schedule."""
    if bracket.format == "league" and bracket.config.get("manual_schedule"):
        raise ValidationError(
            f"{transform}() generates a schedule, which this league supplies itself. "
            f"Regenerate it with generate_league(..., fixtures=...) instead."
        )


def with_home_away(league: Bracket, audit: Audit | None = None) -> Bracket:
    """Rebuild a league as a home/away double round-robin (before any results)."""
    reject_manual(league, "with_home_away")
    b = _rebuild_league(league, double=True)
    record(b, "with_home_away", audit=audit)
    return b


def with_best_of(league: Bracket, best_of: int, audit: Audit | None = None) -> Bracket:
    """Rebuild a league with a new best-of for every match (before any results)."""
    b = _rebuild_league(league, best_of=best_of)
    record(b, "with_best_of", data={"best_of": best_of}, audit=audit)
    return b


def with_points(
    league: Bracket, points: PointsSystem, audit: Audit | None = None
) -> Bracket:
    """Rebuild a league with a points system — W/D/L points and draws (before any results)."""
    b = _rebuild_league(league, points=points)
    record(b, "with_points", audit=audit)
    return b


def with_cross_division(
    league: Bracket, cross_division: CrossDivision, audit: Audit | None = None
) -> Bracket:
    """Rebuild a league with inter-division play layered on (before any results)."""
    reject_manual(league, "with_cross_division")
    b = _rebuild_league(league, cross_division=cross_division)
    record(b, "with_cross_division", audit=audit)
    return b


def with_fixtures(
    league: Bracket,
    fixtures: list[list[tuple[Any, Any]]],
    *,
    from_matchweek: int = 1,
    audit: Audit | None = None,
) -> Bracket:
    """Replace a league's schedule from ``from_matchweek`` onward with a TO-supplied one.

    The other league transforms regenerate the whole season, so they are start-of-season only.
    This one freezes every matchweek *before* ``from_matchweek`` — results and all — and
    rebuilds only the tail. That makes it the **mid-season** primitive: after a withdrawal, a
    postponement pile-up, or any constraint this library does not model, the TO solves the rest
    of the season themselves and hands it in.

    ``fixtures`` takes ``generate_league``'s shape — a list of matchweeks, each a list of
    ``(home_id, away_id)`` — and its first week becomes ``from_matchweek``. The league keeps its
    divisions, points system, tiebreakers and best-of, and each new fixture is labelled by its
    participants' divisions (``None`` when they differ), exactly as a generated one would be.

    Raises if any match at ``from_matchweek`` or later has a result: somebody played that game,
    and discarding it is not this transform's call to make. Unwind it first.
    """
    if league.format != "league":
        raise ValidationError("with_fixtures applies only to a league bracket.")
    if from_matchweek < 1:
        raise ValidationError("Matchweeks are 1-indexed; from_matchweek must be >= 1.")

    if any(m.tiebreak_set for m in league.matches):
        raise BracketStateError("This league has tiebreak matches. cancel_tiebreak() first.")
    last_week = max((_matchweek_of(m) for m in league.matches), default=0)
    if from_matchweek > last_week + 1:
        raise ValidationError(
            f"from_matchweek={from_matchweek} would leave matchweeks "
            f"{last_week + 1}..{from_matchweek - 1} empty; the season ends at {last_week}."
        )

    _validate_fixtures(fixtures, league.participants, offset=from_matchweek - 1)

    played = sorted(
        m.id
        for m in league.matches
        if _matchweek_of(m) >= from_matchweek and m.advancement_type in PLAYED_RESULTS
    )
    if played:
        raise BracketStateError(
            f"Matches {played} at matchweek {from_matchweek} or later already have results; "
            f"with_fixtures will not discard them. Unwind them first, or rebuild from a later "
            f"matchweek."
        )

    b = copy.deepcopy(league)
    rosters = league_divisions(b)
    division_of = {pid: d for d, roster in enumerate(rosters) for pid in roster}
    best_of = int(b.config.get("best_of", 1))

    week_fixtures = [
        [
            (home, away, division_of[home] if _same_div(division_of, home, away) else None)
            for home, away in supplied
        ]
        for supplied in fixtures
    ]
    # Fresh ids, never recycled from the dropped tail: a caller holding a match id from the old
    # schedule should get a lookup failure, not a different fixture wearing the same number.
    id_gen = IdGen(start=max((m.id for m in b.matches), default=0) + 1)

    kept = [m for m in b.matches if _matchweek_of(m) < from_matchweek]
    b.matches = kept + _build_week_matches(week_fixtures, best_of, id_gen, from_matchweek)
    b.rounds = _rounds_for(b.matches, best_of)

    # The board is no longer something `double` / `cross_division` describe, and config must keep
    # describing the board — a rebuild reading a stale flag would regenerate the wrong season.
    b.config["manual_schedule"] = True
    b.config["double"] = False
    b.config.pop("cross_division", None)

    settle_initial(b)
    record(b, "with_fixtures", data={"from_matchweek": from_matchweek}, audit=audit)
    return b
