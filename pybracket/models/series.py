from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .enums import BracketSide
from .match import Match

__all__ = ["Series", "series_for", "apply_series", "plan_after"]


@dataclass(frozen=True)
class Series:
    """How a match is played: its length, whether every game is played, and what each game is.

    - ``best_of``: the series length. A best-of series ends once a side has won more than half.
    - ``play_all``: a fixed-length series instead. All ``best_of`` games are played whatever the
      score, and the side with more game wins takes the match: a Triple Play night, nine games
      between two sides of three, where every game counts. A level series is a draw where draws
      are enabled, and refused where they are not.
    - ``games``: what each game is planned to be, as opaque labels (``"stars_off"``, a ruleset id,
      anything the caller keys by), in the order planned. At most ``best_of`` of them; a best-of
      series may end before the later ones are needed. They may be played in another order: say
      which with ``report_game(..., mode=)``. The library only compares them for equality, and
      sets them by stage with the series length, so "game 2 of every final is Stars On" is one
      call rather than a loop.

    Passed to :func:`~pybracket.set_best_of` anywhere a plain best-of number is accepted.
    """

    best_of: int = 1
    play_all: bool = False
    games: tuple[Any, ...] = ()

    def to_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {"best_of": self.best_of}
        if self.play_all:
            spec["play_all"] = True
        if self.games:
            spec["games"] = list(self.games)
        return spec

    @classmethod
    def from_spec(cls, spec: dict[str, Any]) -> Series:
        return cls(
            best_of=int(spec.get("best_of", 1)),
            play_all=bool(spec.get("play_all", False)),
            games=tuple(spec.get("games", ())),
        )

    @classmethod
    def coerce(cls, value: int | Series) -> Series:
        return value if isinstance(value, Series) else cls(best_of=int(value))


def series_for(config: dict[str, Any], match: Match) -> Series | None:
    """The series ``config["series"]`` assigns to a match, or None if no call ever set one.

    Precedence is most specific first: a ``(side, round)`` override, then a round override (every
    side), then the default.
    """
    spec = config.get("series")
    if not spec:
        return None
    side = match.bracket_side.value
    for s, number, entry in spec.get("sides", []):
        if s == side and int(number) == match.round_number:
            return Series.from_spec(entry)
    for number, entry in spec.get("rounds", []):
        if int(number) == match.round_number:
            return Series.from_spec(entry)
    return Series.from_spec(spec["default"])


def apply_series(match: Match, series: Series) -> None:
    """Write a series onto a match, in place. Games already played keep the mode they were."""
    match.best_of = series.best_of
    match.play_all = series.play_all
    match.game_plan = plan_after(series.games, match.game_plan[: len(match.games)])


def plan_after(planned: Iterable[Any], played: Iterable[Any]) -> list[Any]:
    """The plan with the modes ``played`` first, then what is left in the order it was planned."""
    played, left = list(played), list(planned)
    for mode in played:
        if mode in left:
            left.remove(mode)
    return played + left


def side_of(value: BracketSide | str) -> BracketSide:
    return value if isinstance(value, BracketSide) else BracketSide(value)
