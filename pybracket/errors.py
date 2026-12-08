from __future__ import annotations

__all__ = [
    "PybracketError",
    "BracketStateError",
    "MatchNotFoundError",
    "ParticipantNotFoundError",
    "InvalidResultError",
    "InvariantError",
    "ReseedError",
    "SwissRoundIncompleteError",
    "ValidationError",
]


class PybracketError(Exception):
    """Base class for all pybracket errors."""


class BracketStateError(PybracketError):
    """Operation not valid in the current bracket state."""


class MatchNotFoundError(PybracketError):
    """match_id not in bracket."""


class ParticipantNotFoundError(PybracketError):
    """participant_id not in match."""


class InvalidResultError(PybracketError):
    """winner_id not a participant in the match."""


class ReseedError(PybracketError):
    """Reseeding conflict with completed matches."""


class SwissRoundIncompleteError(PybracketError):
    """advance_swiss_round() called before current round done."""


class ValidationError(PybracketError):
    """Input validation failure (duplicate ids, bad seeds, empty field, etc.)."""


class InvariantError(PybracketError):
    """A bracket breaks a structural rule (see ``check_invariants``). ``problems`` lists each one.

    Raised by a check, never by an operation: it means a bracket is corrupt, so the caller should
    refuse to store it and keep the version it had.
    """

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))
