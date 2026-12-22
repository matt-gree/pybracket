"""Deciding who goes through when the results leave players level."""

from __future__ import annotations

import copy
from typing import Any

from ..errors import BracketStateError, ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.tournament import CutoffTie, Tournament
from ..operations import set_tiebreakers
from ..tiebreakers.base import Tiebreaker
from .corrections import disturbed_phases
from .qualifying import Source, resolve
from .wiring import find_phase, guard_tournament_ended

__all__ = ["break_tie", "cutoff_ties", "set_phase_tiebreakers"]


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
    find_phase(t, phase_id)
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


def _seated_from(t: Tournament, phase_id: str) -> set[Any]:
    """Everyone already holding a place in a phase drawn from this one."""
    return {
        p.id
        for phase in t.phases
        if phase.entrants is not None and any(r.phase == phase_id for r in phase.entrants.sources)
        for b in phase.brackets
        for p in b.participants
    }


def _require_undisturbed(before: Tournament, after: Tournament, phase_id: str) -> None:
    if blocked := disturbed_phases(before, after, phase_id):
        raise BracketStateError(
            f"That changes who advances from phase {phase_id!r}; revert_phase {blocked} first, "
            "then retry."
        )
