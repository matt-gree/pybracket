from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["PointsSystem"]


@dataclass(frozen=True)
class PointsSystem:
    """Points awarded per result for standings-based formats.

    Stored in the bracket/phase config (``config["points_system"]``). With one set, standings
    rank by points first, then the tiebreaker chain; without one, ranking is by record as before.
    ``draws_allowed`` gates whether ``report_draw`` (and even-best-of level series) are permitted.
    Values are floats so chess scoring works directly: ``PointsSystem(win=1, draw=0.5, loss=0)``.
    """

    win: float = 3
    draw: float = 1
    loss: float = 0
    draws_allowed: bool = True

    def points_for(self, wins: int, draws: int, losses: int) -> float:
        return float(self.win * wins + self.draw * draws + self.loss * losses)

    def to_spec(self) -> dict[str, Any]:
        return {
            "win": self.win,
            "draw": self.draw,
            "loss": self.loss,
            "draws_allowed": self.draws_allowed,
        }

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
        )


def _number(v: Any) -> float:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return float(v)
