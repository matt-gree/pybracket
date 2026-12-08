from __future__ import annotations

from typing import Any, Protocol

from .models.audit import Audit, Event
from .models.bracket import Bracket

__all__ = ["record", "carry_history"]


class Logged(Protocol):
    """Anything that keeps a history: a ``Bracket``, or a ``Tournament``.

    They keep *separate* logs, at different granularities, and that is the point. A tournament
    records the phase-level decision (``edit_phase_result``); the phase's bracket records the work
    it took (``unwind_result``, then ``report_result``). Neither is a duplicate of the other.
    """

    events: list[Event]
    seq: int


def record(
    subject: Logged,
    op: str,
    *,
    target: Any = None,
    data: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> None:
    """Append one event to a bracket's or tournament's history, in place.

    In place because every mutating operation already deep-copies its subject before touching it;
    this is called on the copy, just before it is returned.

    One event per *public operation call*, per log — never per match the call happened to touch.
    An ``unwind_result`` that cascades into a dozen matches is one decision by one person, so it is
    one event with the cascade in ``data``.
    """
    # ``seq`` is the authority, since a board loaded without its history has fewer events than
    # its seq. The max() covers a bracket someone built by hand with events but no seq.
    last = subject.events[-1].seq if subject.events else 0
    subject.seq = max(subject.seq, last) + 1
    subject.events.append(
        Event(
            seq=subject.seq,
            op=op,
            target=target,
            data=dict(data) if data else {},
            audit=audit if audit is not None else Audit(),
        )
    )


def carry_history(new: Bracket, old: Bracket) -> None:
    """Move ``old``'s history onto ``new``, which was regenerated from it rather than copied.

    The trap this exists for: transforms like ``with_points`` do not mutate a bracket, they call
    ``generate_league`` and return a *fresh* one — which starts with a fresh history, silently
    dropping everything that came before. Any regenerate path must call this, and there is nothing
    in the code to remind anyone; it is pinned by tests instead.

    ``new``'s own origin event is discarded: it was never created, it was rebuilt, and the
    transform records that itself.
    """
    new.events = [*old.events]
    new.seq = old.seq
