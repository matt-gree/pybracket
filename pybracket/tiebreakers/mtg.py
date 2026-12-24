"""MTG-family percentage tiebreakers (MTR Appendix C): OMW%, GW%, OGW%.

These are *averages* of per-opponent percentages, where Buchholz is a *sum* of opponent
scores. The two agree while everyone has played the same number of rounds and diverge as
soon as drops make match counts unequal — an opponent who went 2-0 and dropped is a
perfect 1.000 here but only two Buchholz points.

Mapping from the MTR's points to this library's game-agnostic inputs:

- Match-win % is "accumulated match points divided by total match points possible in those
  rounds". With a ``PointsSystem`` configured that is ``points / (win_value * rounds)`` —
  exactly the MTR under 3/1/0, and the classic score fraction under chess 1/½/0. Without
  one, draws cannot exist and it reduces to ``wins / rounds``.
- A bye counts as a won round in the recipient's own percentage (the Swiss context already
  scores it as a win) but appends no opponent, so it is "ignored" in OMW%/OGW% exactly as
  the MTR prescribes. Deviation: the MTR credits a bye as a 2-0 *game* score; with
  ``best_of`` varying per match there is no honest game count for an unplayed match, so a
  bye contributes no games to GW% here.
- Every percentage is floored ("if this number is lower than 0.33, use 0.33 instead") —
  the floor applies to a player's own GW% and to each opponent's percentage before
  averaging. ``floor`` is a parameter for circuits that use 1/3 or 0.25.
- A dropped player's percentage runs over the rounds they actually played, which the
  context re-derives from the board for free.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .base import StandingsContext

__all__ = [
    "GameWinPercentage",
    "OpponentGameWinPercentage",
    "OpponentMatchWinPercentage",
    "MTR_FLOOR",
]

MTR_FLOOR = 0.33


def _match_win_pct(ctx: StandingsContext, pid: Any, floor: float) -> float:
    rounds = ctx.wins.get(pid, 0) + ctx.draws.get(pid, 0) + ctx.losses.get(pid, 0)
    if rounds == 0:
        return floor
    ps = ctx.points_system
    if ps is not None and ps.win > 0:
        pct = ctx.points.get(pid, 0.0) / (ps.win * rounds)
    else:
        pct = ctx.wins.get(pid, 0) / rounds
    return max(floor, pct)


def _game_win_pct(ctx: StandingsContext, pid: Any, floor: float) -> float:
    games = ctx.games_won.get(pid, 0) + ctx.games_lost.get(pid, 0)
    if games == 0:
        return floor
    return max(floor, ctx.games_won.get(pid, 0) / games)


def _opponent_average(
    ctx: StandingsContext,
    pid: Any,
    floor: float,
    pct: Callable[[StandingsContext, Any, float], float],
) -> float:
    """Average ``pct`` over every opponent faced; repeats weight per meeting (MTR averages
    per round). No opponents at all — every round a bye — averages to the floor."""
    opponents = ctx.opponents.get(pid, [])
    if not opponents:
        return floor
    return sum(pct(ctx, opp, floor) for opp in opponents) / len(opponents)


class OpponentMatchWinPercentage:
    """MTR OMW%: the average of each opponent's match-win percentage, floored per opponent."""

    name = "opp_match_win_pct"

    def __init__(self, floor: float = MTR_FLOOR) -> None:
        self.floor = floor

    def score(self, participant_id: Any, ctx: StandingsContext) -> float:
        return _opponent_average(ctx, participant_id, self.floor, _match_win_pct)

    def to_spec(self) -> dict[str, Any]:
        return {"type": self.name, "floor": self.floor}


class GameWinPercentage:
    """MTR GW%: the player's own game-win percentage, floored.

    Meaningful only when results are reported per game (``report_game``); with match-level
    reporting nobody has games, every score is the floor, and the tiebreaker is a no-op.
    """

    name = "game_win_pct"

    def __init__(self, floor: float = MTR_FLOOR) -> None:
        self.floor = floor

    def score(self, participant_id: Any, ctx: StandingsContext) -> float:
        return _game_win_pct(ctx, participant_id, self.floor)

    def to_spec(self) -> dict[str, Any]:
        return {"type": self.name, "floor": self.floor}


class OpponentGameWinPercentage:
    """MTR OGW%: the average of each opponent's game-win percentage, floored per opponent."""

    name = "opp_game_win_pct"

    def __init__(self, floor: float = MTR_FLOOR) -> None:
        self.floor = floor

    def score(self, participant_id: Any, ctx: StandingsContext) -> float:
        return _opponent_average(ctx, participant_id, self.floor, _game_win_pct)

    def to_spec(self) -> dict[str, Any]:
        return {"type": self.name, "floor": self.floor}
