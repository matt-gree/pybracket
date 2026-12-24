from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._copy import copy_flat, copy_stats, remember, shallow

__all__ = ["Game"]


@dataclass
class Game:
    """One game of a best-of-N series within a :class:`Match`.

    A match reported game-by-game (via ``report_game``) accumulates a ``Game`` per game; a
    match reported with the ``report_result`` shortcut keeps no game log. ``winner_id`` is
    ``None`` only for a drawn game (allowed where draws are enabled).
    """

    number: int  # 1-based position within the match's series
    winner_id: Any | None
    loser_id: Any | None
    stats: dict[str, dict[Any, float]] = field(default_factory=dict)
    # Blessed channel the ranking engine reads: {stat_name: {participant_id: value}}.
    metadata: dict[str, Any] = field(default_factory=dict)
    # Caller's per-game scratch (timestamps, raw scores, …). The engine never reads it.
    decided_in: str | None = None  # how it was won, as the caller's own label ("extra innings")

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Game:
        # See models/_copy.py: copy what this model owns, share only immutable values.
        new = shallow(self)
        new.stats = copy_stats(self.stats)
        new.metadata = copy_flat(self.metadata)
        return remember(memo, self, new)
