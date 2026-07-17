from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["Audit", "Event"]


@dataclass(frozen=True)
class Audit:
    """Who did this, when, and why — all caller-supplied. Accepted by any mutating operation.

    The library never fills these in. It has no clock: stamping wall-clock time would mean it
    could not record a season that already happened (import a 2019 season and every event reads
    today), and it would stop every operation being a pure function of its inputs. It has no
    notion of identity either — ``by`` is an opaque id, exactly like ``Participant.id``, and the
    library carries it without interpreting it. There are deliberately no roles and no
    permissions: that is authorization, and it is the caller's.
    """

    by: Any = None
    # Opaque actor id. int, UUID, str — the library never reads it.

    at: str | int | float | None = None
    # A caller-supplied timestamp: an ISO string, a unix int, whatever the caller keys time by.
    # Deliberately *not* `Any`/`datetime`: a datetime would serialize only by being coerced to a
    # string, so it would not round-trip as itself. Narrowing the type moves that failure from
    # `bracket_to_json` to the call site, where mypy catches it.

    note: dict[str, Any] = field(default_factory=dict)
    # Caller scratch — a reason, a ticket ref, anything. Never read, like `Match.metadata`.


@dataclass(frozen=True)
class Event:
    """One entry in a bracket's history: one public operation call that changed it.

    The log is append-only, and is a *history*, not an undo stack — an undo stack is LIFO, and
    reinstating a team three matchweeks after they withdrew is not. Entries instead carry enough
    to reverse themselves individually (``data``), and the operations that reverse them check
    first that nothing since has touched what they would restore.
    """

    seq: int  # 1-based, monotonic within a bracket. The stable handle for an entry.
    op: str  # "report_result", "withdraw", ... A string, not an enum: an old reader must be
    # able to load a payload written by a newer one, and an enum would raise on an unknown member.
    target: Any = None  # The match/participant id the op names, where it names one.
    data: dict[str, Any] = field(default_factory=dict)
    # What changed, plus undo data where the engine cannot re-derive it. Only ever a snapshot of
    # what is otherwise unrecoverable: the board stays the source of truth for the board.
    audit: Audit = field(default_factory=Audit)
