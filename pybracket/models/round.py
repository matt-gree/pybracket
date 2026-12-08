from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from ._copy import remember
from .enums import BracketSide

__all__ = ["Round"]


@dataclass
class Round:
    number: int
    bracket_side: BracketSide
    match_ids: list[int]
    name: str  # Human-readable. See naming/round_names.py
    best_of: int | None = None  # If set at round level, overrides match defaults

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Round:
        # See models/_copy.py: copy what this model owns, share only immutable values.
        new = copy.copy(self)
        new.match_ids = list(self.match_ids)
        return remember(memo, self, new)
