from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from ._copy import copy_flat, remember

__all__ = ["Participant"]


@dataclass
class Participant:
    id: Any  # Caller-defined. int, UUID, str — library is agnostic.
    seed: int  # 1-indexed. Seed 1 = best.
    name: str
    stats: dict[str, Any] = field(default_factory=dict)
    # stats holds caller-defined values for tiebreakers, e.g.:
    # {'run_differential': 12, 'runs_scored': 45, 'glicko_rating': 1823}
    withdrawn: bool = False
    # Set by withdraw(); a blessed channel the engine reads, because "do not pair this player in
    # round 5" is a fact about a round that does not exist yet, so no Match can carry it. The flag
    # only stops *future* pairings — everything else the policy did is materialized into the
    # matches, so standings keep re-deriving from the board. See WITHDRAWAL_DESIGN.md.

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Participant:
        # See models/_copy.py: copy what this model owns, share only immutable values.
        new = copy.copy(self)
        new.stats = copy_flat(self.stats)
        return remember(memo, self, new)
