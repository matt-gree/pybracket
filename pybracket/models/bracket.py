from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from ._copy import remember, shallow
from .audit import Event
from .enums import BracketState
from .match import Match
from .participant import Participant
from .round import Round

__all__ = ["Bracket"]


@dataclass
class Bracket:
    format: str  # 'single_elim', 'double_elim', etc.
    state: BracketState
    participants: list[Participant]
    matches: list[Match]
    rounds: list[Round]
    config: dict[str, Any] = field(default_factory=dict)
    # config keys by format:
    #   single_elim:  third_place_match (bool)
    #   double_elim:  grand_final_reset (bool)
    #   swiss:        rounds (int), pairing_method (PairingMethod),
    #                 tiebreakers (list[str]), allow_bye (bool)
    #   gauntlet:     style ('single' | 'dual'), opponent_choice (bool),
    #                 choice_scope ('round' | 'semifinals')
    events: list[Event] = field(default_factory=list)
    # Append-only history: one entry per public operation call. See AUDIT_LOG_DESIGN.md.
    seq: int = 0
    # The seq of the latest event: a version number that bumps once per operation call. It is
    # kept apart from ``events`` so it survives saving a board without its history
    # (``bracket_to_dict(..., include_events=False)``), and a caller can use it as the row's
    # optimistic-lock version. ``events`` may then hold only some entries, or none.

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Bracket:
        """A full, independent copy, at about a tenth of the generic deep copy's cost.

        Every operation starts by copying its input, so this is on every request's path. See
        models/_copy.py for what is copied and what is safely shared (frozen history entries).
        """
        if memo is None:
            memo = {}
        new = shallow(self)
        remember(memo, self, new)
        new.participants = [p.__deepcopy__(memo) for p in self.participants]
        new.matches = [m.__deepcopy__(memo) for m in self.matches]
        new.rounds = [r.__deepcopy__(memo) for r in self.rounds]
        new.config = copy.deepcopy(self.config, memo)
        # Append-only, and each Event is frozen: a new list, the same entries.
        new.events = list(self.events)
        return new
