from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._copy import copy_flat, copy_list, copy_stats, remember, shallow
from .enums import AdvancementType, BracketSide, ByeCredit, MatchStatus
from .game import Game

__all__ = ["Match"]

TIEBREAK_SET = "tiebreak_set"
"""Metadata key marking a match that only separates players who finished level."""


@dataclass
class Match:
    id: int
    round_number: int
    bracket_side: BracketSide
    participant1_id: Any | None  # None = slot not yet filled (PENDING) or BYE
    participant2_id: Any | None
    winner_id: Any | None
    loser_id: Any | None
    advancement_type: AdvancementType | None
    next_winner_match_id: int | None  # Where winner advances to
    next_loser_match_id: int | None  # Where loser drops (double elim only)
    status: MatchStatus
    best_of: int = 1  # BO1 default; TO can set per match or per round
    metadata: dict[str, Any] = field(default_factory=dict)
    # metadata: caller attaches game IDs, timestamps, scores, etc.
    # Library never reads metadata. It is returned as-is in unwind signals.
    games: list[Game] = field(default_factory=list)
    # Per-game series log (empty when the match was reported with report_result).
    stats: dict[str, dict[Any, float]] = field(default_factory=dict)
    # Match-level stat contributions when no game log is kept: {stat_name: {participant_id: v}}.
    play_all: bool = False
    # False: a best-of series ends once a side has won more than half (best_of // 2 + 1).
    # True: a fixed-length series, every one of the best_of games is played, and the side with
    # more game wins takes the match. Level after an even length is a draw where draws are
    # enabled, and otherwise goes to one more game.
    game_plan: list[Any] = field(default_factory=list)
    # What each game is planned to be, as opaque caller labels (a ruleset id, "stars_off"):
    # game_plan[i] is game i + 1. Set with best_of via a Series. A game reported out of order
    # moves its mode up to its place, so the modes played are always the front of the list.
    bye_credit: ByeCredit | None = None
    # Set only on *awarded* byes (requested half-point byes, late-entry credit): what this
    # bye scores for its recipient. None = structural bye, scored by the format's default.
    decided_in: str | None = None
    # How a match reported in one go was won, as the caller's own label ("extra innings"), for a
    # points system that scores it differently. Read ``how_decided``, which covers a game log too.

    def __repr__(self) -> str:
        """One line with what matters: ``<Match 5: winners round 2, 1 vs 4, ready>``."""
        p1, p2 = ("?" if p is None else repr(p) for p in (self.participant1_id, self.participant2_id))
        if self.winner_id is not None and self.loser_id is not None:
            who = f"{self.winner_id!r} beat {self.loser_id!r}"
        else:
            who = f"{p1} vs {p2}"
        score = " {}-{}".format(*self.series_score) if self.games else ""
        side = self.bracket_side.value.replace("_", " ")
        return f"<Match {self.id}: {side} round {self.round_number}, {who}{score}, {self.status.value}>"

    @property
    def tiebreak_set(self) -> int | None:
        """Which set of tiebreak matches this belongs to (see ``play_tiebreak``), or ``None``."""
        return self.metadata.get(TIEBREAK_SET)

    @property
    def is_grand_final_reset(self) -> bool:
        """The second grand-final set, played only if the losers-bracket finalist wins the first."""
        return self.round_number == 2 and self.bracket_side is BracketSide.GRAND_FINAL

    @property
    def series_score(self) -> tuple[int, int]:
        """Games won by (participant1, participant2) across the logged games."""
        p1, p2 = self.participant1_id, self.participant2_id
        w1 = sum(1 for g in self.games if g.winner_id == p1)
        w2 = sum(1 for g in self.games if g.winner_id == p2)
        return (w1, w2)

    @property
    def how_decided(self) -> str | None:
        """The ``decided_in`` label of the result: its last game's, if reported game by game.

        A ``play_all`` series is won on all its games, so its last one alone doesn't decide it.
        """
        if not self.games:
            return self.decided_in
        whole = self.play_all and self.best_of > 1
        return None if whole else self.games[-1].decided_in

    @property
    def modes_left(self) -> list[Any]:
        """The planned modes still to play, next first. Empty once the match is settled."""
        settled = self.status in (MatchStatus.COMPLETED, MatchStatus.BYE, MatchStatus.NOT_NEEDED)
        return [] if settled else self.game_plan[len(self.games) :]

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> Match:
        # See models/_copy.py: copy what this model owns, share only immutable values.
        new = shallow(self)
        new.metadata = copy_flat(self.metadata) if self.metadata else {}
        new.games = [g.__deepcopy__(memo) for g in self.games] if self.games else []
        new.stats = copy_stats(self.stats) if self.stats else {}
        new.game_plan = copy_list(self.game_plan) if self.game_plan else []
        return remember(memo, self, new)
