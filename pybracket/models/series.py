from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .enums import BracketSide
from .match import Match

__all__ = ["Series", "series_for", "apply_series", "plan_after", "series_over", "as_label"]


@dataclass(frozen=True)
class Series:
    """How a match is played: its length, whether every game is played, and what each game is.

    - ``best_of``: the series length. A best-of series ends once a side has won more than half.
    - ``play_all``: a fixed-length series instead. All ``best_of`` games are played whatever the
      score, and the side with more game wins takes the match: a Triple Play night, nine games
      between two teams of three, where every game counts. An even length can end level (two
      teams of two is four games): that is a draw where draws are enabled, and one deciding game
      is played where they are not.
    - ``games``: what each game is planned to be, as opaque labels (``"stars_off"``, a ruleset id,
      a pairing like ``("Mario", "Wario")``), in the order planned. At most ``best_of`` of them; a best-of
      series may end before the later ones are needed. They may be played in another order: say
      which with ``report_game(..., mode=)``. The library only compares them for equality, and
      sets them by stage with the series length, so "game 2 of every final is Stars On" is one
      call rather than a loop.

    Passed to :func:`~pybracket.set_best_of` anywhere a plain best-of number is accepted.
    """

    best_of: int = 1
    play_all: bool = False
    games: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "games", tuple(as_label(g) for g in self.games))

    def to_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {"best_of": self.best_of}
        if self.play_all:
            spec["play_all"] = True
        if self.games:
            spec["games"] = [_as_json(g) for g in self.games]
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

    Precedence is most specific first: the two players' own, a ``(side, round)`` override, a round
    override (every side), the kind of matchup in a league, then the default.
    """
    spec = config.get("series")
    if not spec:
        return None
    pair = {match.participant1_id, match.participant2_id}
    for first, second, entry in spec.get("pairs", []):
        if pair == {first, second}:
            return Series.from_spec(entry)
    side = match.bracket_side.value
    for s, number, entry in spec.get("sides", []):
        if s == side and int(number) == match.round_number:
            return Series.from_spec(entry)
    for number, entry in spec.get("rounds", []):
        if int(number) == match.round_number:
            return Series.from_spec(entry)
    if listed := spec.get("matchups"):
        kinds = _matchup_kinds(config, match)
        found = {(tuple(sorted(key)) if isinstance(key, (list, tuple)) else key): entry
                 for key, entry in listed}
        for kind in kinds:
            if kind in found:
                return Series.from_spec(found[kind])
    return Series.from_spec(spec["default"])


def _matchup_kinds(config: dict[str, Any], match: Match) -> tuple[Any, ...]:
    """What a league calls a match: its two divisions' numbers, then ``"division"`` and so on."""
    rosters = config.get("divisions") or []
    of = [
        next((d for d, roster in enumerate(rosters) if pid in roster), 0)
        for pid in (match.participant1_id, match.participant2_id)
    ]
    divisions = tuple(sorted(of))
    if of[0] == of[1]:
        return divisions, "division"
    together = any(set(of) <= set(group) for group in config.get("conferences") or [])
    return divisions, "conference" if together else "others"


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


def as_label(value: Any) -> Any:
    """A game label as it is kept: a pair is a tuple, though JSON hands it back as a list."""
    return tuple(as_label(v) for v in value) if isinstance(value, (list, tuple)) else value


def _as_json(label: Any) -> Any:
    return [_as_json(v) for v in label] if isinstance(label, tuple) else label


def series_over(m: Match, draws: bool) -> bool:
    """Whether the games logged end the series.

    A best-of ends at the clinch, a play-all at its last game. A play-all level at full length is
    a draw where ``draws`` are allowed, and otherwise goes to one more game.
    """
    w1, w2 = m.series_score
    if not m.play_all and max(w1, w2) >= m.best_of // 2 + 1:
        return True
    return len(m.games) >= m.best_of and (draws or w1 != w2 or not m.play_all)


def side_of(value: BracketSide | str) -> BracketSide:
    return value if isinstance(value, BracketSide) else BracketSide(value)
