from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..errors import ValidationError
from .enums import AdvancementType
from .match import Match

__all__ = ["PointsSystem"]


@dataclass(frozen=True)
class PointsSystem:
    """Points awarded per result for standings-based formats.

    Stored in the bracket/phase config (``config["points_system"]``). With one set, standings
    rank by points first, then the tiebreaker chain; without one, ranking is by record as before.
    ``draws_allowed`` gates whether ``report_draw`` (and even-best-of level series) are permitted.
    Values are floats so chess scoring works directly: ``PointsSystem(win=1, draw=0.5, loss=0)``.

    A win can be worth more or less for how it was won. Both options give ``(winner, loser)``
    points, and anything they don't list is worth a plain win and loss:

    - ``scores``, by the games won in a series reported game by game. Taking a best of 3 in
      straight games is worth 3, and going the distance is worth 2 and 1:
      ``PointsSystem(win=3, loss=0, scores={(2, 1): (2, 1)})``.
    - ``decided_in``, by the ``decided_in`` label the result was reported with. The loser gets a
      point for reaching extra innings:
      ``PointsSystem(win=2, loss=0, decided_in={"extra innings": (2, 1)})``.

    A result with a listed label is scored by that label, whatever its score. Forfeits and byes are
    always a plain win and loss.
    """

    win: float = 3
    draw: float = 1
    loss: float = 0
    draws_allowed: bool = True
    scores: Mapping[tuple[int, int], tuple[float, float]] = field(default_factory=dict, hash=False)
    decided_in: Mapping[str, tuple[float, float]] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        for score in self.scores:
            if len(score) != 2 or not score[0] > score[1] >= 0:
                raise ValidationError(
                    f"scores are (winner's games, loser's games), such as (2, 1); got {score!r}."
                )
        for name, table in (("scores", self.scores), ("decided_in", self.decided_in)):
            for key, pair in table.items():
                if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                    raise ValidationError(
                        f"{name}[{key!r}] must be the (winner, loser) points; got {pair!r}."
                    )

    def points_for(self, wins: int, draws: int, losses: int) -> float:
        return float(self.win * wins + self.draw * draws + self.loss * losses)

    def points_of(self, m: Match) -> tuple[float, float]:
        """What a won match is worth to its winner and its loser."""
        if m.advancement_type is AdvancementType.RESULT:
            if m.how_decided in self.decided_in:
                won, lost = self.decided_in[m.how_decided or ""]
                return won, lost
            if self.scores and m.games:
                high, low = m.series_score
                if m.winner_id == m.participant2_id:
                    high, low = low, high
                if (high, low) in self.scores:
                    won, lost = self.scores[high, low]
                    return won, lost
        return self.win, self.loss

    def to_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {
            "win": self.win,
            "draw": self.draw,
            "loss": self.loss,
            "draws_allowed": self.draws_allowed,
        }
        if self.scores:
            spec["scores"] = {f"{a}-{b}": list(pair) for (a, b), pair in self.scores.items()}
        if self.decided_in:
            spec["decided_in"] = {label: list(pair) for label, pair in self.decided_in.items()}
        return spec

    @classmethod
    def coerce(cls, value: Any) -> PointsSystem | None:
        """A config's ``points_system`` however it is carried — live object, spec dict, or absent."""
        if isinstance(value, PointsSystem):
            return value
        if isinstance(value, dict):
            return cls.from_spec(value)
        return None

    @classmethod
    def from_spec(cls, spec: dict[str, Any]) -> PointsSystem:
        # An int stays an int, so a reloaded bracket re-saves to the same JSON (3, not 3.0).
        return cls(
            win=_number(spec.get("win", 3)),
            draw=_number(spec.get("draw", 1)),
            loss=_number(spec.get("loss", 0)),
            draws_allowed=bool(spec.get("draws_allowed", True)),
            scores={_score(k): _pair(k, v) for k, v in spec.get("scores", {}).items()},
            decided_in={str(k): _pair(k, v) for k, v in spec.get("decided_in", {}).items()},
        )


def _score(key: Any) -> tuple[int, int]:
    """A score as JSON has it, ``"2-1"``, or as Python does, ``(2, 1)``."""
    try:
        high, low = key.split("-") if isinstance(key, str) else key
        return int(high), int(low)
    except (TypeError, ValueError):
        raise ValidationError(f'A series score is written "2-1"; got {key!r}.') from None


def _pair(key: Any, value: Any) -> tuple[float, float]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValidationError(f"{key!r} must be the [winner, loser] points; got {value!r}.")
    return _number(value[0]), _number(value[1])


def _number(v: Any) -> float:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return float(v)
