from __future__ import annotations

from enum import Enum
from typing import TypeVar

from ..errors import ValidationError

__all__ = [
    "MatchStatus",
    "BracketSide",
    "AdvancementType",
    "BracketState",
    "PairingMethod",
    "SwissEditPolicy",
    "WithdrawalPolicy",
    "SettlePolicy",
    "TiePolicy",
    "BracketFormat",
    "OPEN_STATUSES",
    "STANDINGS_FORMATS",
    "REAL_RESULTS",
    "PLAYED_RESULTS",
]


E = TypeVar("E", bound="_Enum")


class _Enum(Enum):
    """An enum hashed by identity. Members are singletons, so this means the same thing, but
    ``Enum``'s own hash runs Python code, on every set or dict lookup in every loop over matches.
    """

    __hash__ = object.__hash__

    @classmethod
    def coerce(cls: type[E], value: E | str) -> E:
        """The member itself, or the one with this value, so callers can pass ``"forfeit"``.

        Every public function that takes an enum starts here. Code past that point compares
        members with ``is``, where a string would silently match nothing.
        """
        if isinstance(value, cls):
            return value
        try:
            return cls(value)
        except ValueError:
            options = ", ".join(repr(m.value) for m in cls)
            raise ValidationError(f"{value!r} is not a {cls.__name__}: use one of {options}.") from None


class MatchStatus(_Enum):
    PENDING = "pending"  # Waiting on a prior match to resolve
    READY = "ready"  # Both participants known, match can be played
    BYE = "bye"  # Auto-advance, no game played
    COMPLETED = "completed"  # Result reported
    PENDING_CHOICE = "pending_choice"  # Gauntlet: higher seed must pick an opponent first
    NOT_NEEDED = "not_needed"  # Match existed in the structure but was never required to be played


class BracketSide(_Enum):
    WINNERS = "winners"
    LOSERS = "losers"
    GRAND_FINAL = "grand_final"


class AdvancementType(_Enum):
    RESULT = "result"  # Normal match result
    BYE = "bye"  # Planned bye (no opponent)
    FORFEIT = "forfeit"  # Opponent no-showed or withdrew mid-match
    WALKOVER = "walkover"  # Opponent disqualified
    DRAW = "draw"  # No winner (standings formats only, where draws are enabled)
    DOUBLE_FORFEIT = "double_forfeit"  # Neither side turned up: a loss for both, no winner


class BracketState(_Enum):
    # Standalone generate_* brackets are born PUBLISHED (reseed() still works until a match is
    # played). DRAFT appears in the tournament flow — draft_phase builds a reviewable proposal
    # that publish_phase locks in — or when a generator is called with state=DRAFT explicitly.
    DRAFT = "draft"  # TO still editing seeds/config, not started
    PUBLISHED = "published"  # Bracket locked, matches being played
    COMPLETE = "complete"  # All matches resolved


class ByeCredit(_Enum):
    """What an *awarded* bye scores for its recipient (``Match.bye_credit``).

    ``WIN`` is a full-point bye (what a structural Swiss bye scores), ``DRAW`` is the
    chess half-point bye (draw-equivalent, so it maps to any points scale), ``ZERO``
    marks the absence on the board without scoring anything. A bye match with no
    ``bye_credit`` is structural — the format decides what it scores (Swiss: a win;
    round robin and elimination: nothing).
    """

    WIN = "win"
    DRAW = "draw"
    ZERO = "zero"


class PairingMethod(_Enum):
    MONRAD = "monrad"
    DUTCH = "dutch"
    BUCHHOLZ = "buchholz"
    # The CS2-Major Swiss: round 1 splits by seed like DUTCH; later rounds order each score
    # group by Buchholz (hardest schedule first) and pair the group's ends inward.


class SwissEditPolicy(_Enum):
    """What happens to already-paired later Swiss rounds when an earlier result is corrected.

    Correcting a result changes the standings the later rounds were paired from, so those
    pairings may no longer be the ones Swiss would have produced. There is no universally right
    answer — voiding real games and keeping stale pairings are both defensible — so the caller
    picks. Use :func:`~pybracket.swiss_edit_impact` to see the consequences of each first.
    """

    KEEP = "keep"  # Leave later rounds exactly as paired; the correction only moves standings.
    SWAP = "swap"  # Swap the two entrants wherever they appear later (keeps the schedule shape).
    REGENERATE = "regenerate"  # Void every later round and re-pair from the corrected standings.
    REGENERATE_UNPLAYED = "regenerate_unplayed"  # Re-pair only the trailing rounds with no results.


class WithdrawalPolicy(_Enum):
    """What happens to a withdrawn participant's record when they stop competing.

    A team folding mid-season leaves a table where they played 12 of 18 games and everyone else
    played 18. Real competitions answer that three different ways, and which is right lives in the
    competition's own rulebook, not in anything the library can see — so the caller picks. Preview
    the consequences with :func:`~pybracket.withdrawal_impact` first.

    The first two settle only the matches left unplayed; results already played stand. ``EXPUNGE``
    is the one that reaches backwards, so it is the one to be careful with: it rewrites *other*
    participants' records, and it only means anything where the precedent exists.
    """

    FORFEIT_REMAINING = "forfeit_remaining"  # Unplayed matches become FORFEIT wins for the opponent.
    VOID_REMAINING = "void_remaining"  # Unplayed matches become NOT_NEEDED; nobody is credited.
    EXPUNGE = "expunge"  # Struck from the competition: they and all their matches leave the board.


class SettlePolicy(_Enum):
    """How a table is ranked when it was ended with matches unplayed.

    Records are then uneven, and somebody gains or loses by it whichever way they are compared, so
    the caller picks. ``TOTAL`` favours whoever played more, ``AVERAGE`` whoever stopped while
    ahead. The other two deal with the no-shows, the players who left most of their matches
    unplayed, and then compare everyone else by average. Use
    :func:`~pybracket.ending_options` to see the table each would give.
    """

    TOTAL = "total"  # Rank on wins (or points) as they stand. An unplayed match is worth nothing.
    AVERAGE = "average"  # Rank on wins (or points) per match played.
    DROP_NO_SHOWS = "drop_no_shows"  # Results against a no-show don't count for anyone.
    FORFEIT_NO_SHOWS = "forfeit_no_shows"  # A no-show loses each match they left unplayed.


class TiePolicy(_Enum):
    """What to do when finishers are level and only some of them can go through to a phase."""

    REFUSE = "refuse"  # Name them, so the organizer can separate them first.
    SEED = "seed"  # The better seeds go through.


class BracketFormat(_Enum):
    SINGLE_ELIM = "single_elim"
    DOUBLE_ELIM = "double_elim"
    ROUND_ROBIN = "round_robin"
    SWISS = "swiss"
    GAUNTLET = "gauntlet"
    LEAGUE = "league"  # round-robin season with schedule, points, divisions, cross-division play
    # "pools" is not a bracket format: it is a phase of N parallel round-robin brackets
    # (Phase(format="round_robin", groups=N)). See pybracket/tournament.py.


# Formats ranked by standings, where nobody advances and so a draw is meaningful.
STANDINGS_FORMATS = frozenset({"round_robin", "swiss", "league"})

# A match with these is still to be played.
OPEN_STATUSES = frozenset({MatchStatus.PENDING, MatchStatus.READY, MatchStatus.PENDING_CHOICE})

# Results that count as a win for one side and a loss for the other.
REAL_RESULTS = frozenset(
    {AdvancementType.RESULT, AdvancementType.FORFEIT, AdvancementType.WALKOVER}
)

# A reported result of any kind, with or without a winner: a match somebody actually played. The test for
# "has this started?", as distinct from REAL_RESULTS, which is "does this count as a win/loss?".
PLAYED_RESULTS = REAL_RESULTS | {AdvancementType.DRAW, AdvancementType.DOUBLE_FORFEIT}
