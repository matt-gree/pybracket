"""Deciding who goes through when the results leave players level."""

from __future__ import annotations

import copy
from typing import Any

from ..errors import BracketStateError, ParticipantNotFoundError, ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.tournament import CutoffTie, Tournament
from ..operations import adjust_points, set_tiebreakers
from ..tiebreakers.base import Tiebreaker
from .corrections import disturbed_phases
from .qualifying import Source, resolve
from .wiring import find_phase, guard_tournament_ended, table_phase

__all__ = ["adjust_phase_points", "break_tie", "cutoff_ties", "set_phase_tiebreakers"]


def cutoff_ties(t: Tournament, phase_id: str) -> list[CutoffTie]:
    """The ties that decide who goes through to a phase and are still unsettled.

    Covers every source group that has finished. ``draft_phase`` refuses while there are any.
    """
    phase = find_phase(t, phase_id)
    if phase.entrants is None:
        return []
    seated = {p.id for b in phase.brackets for p in b.participants} or None
    return resolve(t, phase, seated=seated).ties


def break_tie(
    t: Tournament, phase_id: str, order: list[Any], *, audit: Audit | None = None
) -> Tournament:
    """Put players who finished ``phase_id`` level in order, best first.

    For a tie settled off the board: a coin toss, a one-inning decider, a ruling. ``order`` names
    everyone in the tie, as :func:`cutoff_ties` lists them. It works for players level in one
    group and for those level across groups, and applies only while exactly they are level, so a
    corrected result can't leave a stale ruling behind. Calling it again replaces the order.
    """
    guard_tournament_ended(t)
    table_phase(t, phase_id)
    new = copy.deepcopy(t)
    orders = new.config.setdefault("tie_orders", {}).setdefault(phase_id, [])
    orders[:] = [o for o in orders if set(o) != set(order)]
    source = Source(new, phase_id, keep=_seated_from(t, phase_id))
    level = [
        {p.id for p in cohort}
        for g in range(source.group_count) if source.finished(g)
        for cohort in source.cohorts(g)
    ]
    if source.finished():
        level += [{p.id for _, p in c} for c in (*source.across(), *source.overall())]
        refs = {
            (r.conference, r.after)
            for p in new.phases if p.entrants is not None
            for r in p.entrants.refs if r.phase == phase_id
        }
        for conference, after in refs - {(None, 0)}:
            rankings = (source.across(conference), source.overall(conference, after))
            level += [{p.id for _, p in c} for ranking in rankings for c in ranking]
    if len(order) < 2 or len(set(order)) != len(order) or set(order) not in level:
        raise ValidationError(
            f"{order!r} are not exactly the players who finished {phase_id!r} level. "
            "cutoff_ties() lists the ties that matter."
        )
    orders.append(list(order))
    _require_undisturbed(t, new, phase_id)
    record(new, "break_tie", target=phase_id, data={"order": list(order)}, audit=audit)
    return new


def set_phase_tiebreakers(
    t: Tournament,
    phase_id: str,
    tiebreakers: list[Tiebreaker] | list[dict[str, Any]] | None,
    *,
    audit: Audit | None = None,
) -> Tournament:
    """Change how every group of a phase separates players who finish level.

    See :func:`~pybracket.set_tiebreakers`. Refused once a later phase holds somebody the new
    order would replace.
    """
    guard_tournament_ended(t)
    new = copy.deepcopy(t)
    phase = find_phase(new, phase_id)
    if not phase.brackets:
        raise BracketStateError(f"Phase {phase_id!r} has no brackets yet.")
    phase.brackets = [set_tiebreakers(b, tiebreakers, audit=audit) for b in phase.brackets]
    specs = phase.brackets[0].config.get("tiebreakers")
    phase.config = {k: v for k, v in phase.config.items() if k != "tiebreakers"}
    if specs is not None:
        phase.config["tiebreakers"] = specs
    _require_undisturbed(t, new, phase_id)
    record(new, "set_phase_tiebreakers", target=phase_id, data={"tiebreakers": specs}, audit=audit)
    return new


def adjust_phase_points(
    t: Tournament,
    phase_id: str,
    participant_id: Any,
    amount: float,
    *,
    reason: str | None = None,
    audit: Audit | None = None,
) -> Tournament:
    """Take points off somebody in one of a phase's tables, or give them some.

    See :func:`~pybracket.adjust_points`. Refused once a later phase holds somebody the change
    would replace.
    """
    guard_tournament_ended(t)
    new = copy.deepcopy(t)
    phase = find_phase(new, phase_id)
    group = next(
        (i for i, b in enumerate(phase.brackets)
         if any(p.id == participant_id for p in b.participants)), None,
    )
    if group is None:
        raise ParticipantNotFoundError(
            f"Participant {participant_id!r} is not in phase {phase_id!r}.",
            participant_id=participant_id,
        )
    phase.brackets[group] = adjust_points(
        phase.brackets[group], participant_id, amount, reason=reason, audit=audit
    )
    _require_undisturbed(t, new, phase_id)
    record(new, "adjust_phase_points", target=phase_id,
           data={"participant_id": participant_id, "amount": amount, "reason": reason}, audit=audit)
    return new


def _seated_from(t: Tournament, phase_id: str) -> set[Any]:
    """Everyone already holding a place in a phase drawn from this one."""
    return {
        p.id
        for phase in t.phases
        if phase.entrants is not None and any(r.phase == phase_id for r in phase.entrants.refs)
        for b in phase.brackets
        for p in b.participants
    }


def _require_undisturbed(before: Tournament, after: Tournament, phase_id: str) -> None:
    if blocked := disturbed_phases(before, after, phase_id):
        raise BracketStateError(
            f"That changes who advances from phase {phase_id!r}; revert_phase {blocked} first, "
            "then retry."
        )
