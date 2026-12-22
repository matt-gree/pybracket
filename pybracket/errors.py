from __future__ import annotations

from typing import Any, ClassVar

__all__ = [
    "PybracketError",
    "BracketStateError",
    "CutoffTieError",
    "MatchNotFoundError",
    "ParticipantNotFoundError",
    "InvalidResultError",
    "InvariantError",
    "ReseedError",
    "SwissRoundIncompleteError",
    "ValidationError",
]


class PybracketError(Exception):
    """Base class for all pybracket errors.

    Each class carries a stable ``code`` (never reworded, so a caller can branch on it) and a
    ``kind`` saying what went wrong in terms any transport can map:

    - ``not_found``: the request names a match or participant the bracket doesn't have.
    - ``conflict``: the request is well formed, but the bracket's current state refuses it
      (the match is already decided, the round isn't finished). Refresh and decide again.
    - ``invalid``: the request itself is wrong, whatever the state.
    - ``internal``: the bracket is corrupt; nothing the caller sent caused it.

    The library has no notion of HTTP. A web caller maps ``kind`` to a status in one place, e.g.
    404, 409, 422 and 500. ``details`` holds the ids involved, where the raise site names them.
    """

    code: ClassVar[str] = "pybracket_error"
    kind: ClassVar[str] = "invalid"

    def __init__(self, message: str = "", **details: Any) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = details

    def to_dict(self) -> dict[str, Any]:
        """``{code, kind, message, details}``: an error body a caller can send as it is."""
        return {
            "code": self.code,
            "kind": self.kind,
            "message": str(self),
            "details": dict(self.details),
        }


class BracketStateError(PybracketError):
    """Operation not valid in the current bracket state."""

    code = "bracket_state"
    kind = "conflict"


class CutoffTieError(BracketStateError):
    """Finishers are level across a phase's cutoff. ``ties`` lists each one, a ``CutoffTie``."""

    code = "cutoff_tie"

    def __init__(self, message: str = "", ties: Any = ()) -> None:
        self.ties = list(ties)
        super().__init__(message, ties=[
            {**vars(tie), "participant_ids": list(tie.participant_ids)} for tie in self.ties
        ])


class MatchNotFoundError(PybracketError):
    """match_id not in bracket."""

    code = "match_not_found"
    kind = "not_found"


class ParticipantNotFoundError(PybracketError):
    """participant_id not in the bracket (or tournament)."""

    code = "participant_not_found"
    kind = "not_found"


class InvalidResultError(PybracketError):
    """A result the match can't take: a winner who isn't in it, a draw where draws are off."""

    code = "invalid_result"
    kind = "invalid"


class ReseedError(PybracketError):
    """Reseeding conflict with completed matches."""

    code = "reseed_conflict"
    kind = "conflict"


class SwissRoundIncompleteError(PybracketError):
    """advance_swiss_round() called before current round done."""

    code = "swiss_round_incomplete"
    kind = "conflict"


class ValidationError(PybracketError, ValueError):
    """Input validation failure (duplicate ids, bad seeds, empty field, etc.).

    Also a ``ValueError``, since that is what it is, so code catching the builtin still works.
    """

    code = "validation"
    kind = "invalid"


class InvariantError(PybracketError):
    """A bracket breaks a structural rule (see ``check_invariants``). ``problems`` lists each one.

    Raised by a check, never by an operation: it means a bracket is corrupt, so the caller should
    refuse to store it and keep the version it had.
    """

    code = "invariant"
    kind = "internal"

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems), problems=self.problems)
