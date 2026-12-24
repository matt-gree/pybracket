"""Letting somebody into an event that is already under way."""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import Any

from ..errors import BracketStateError, ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.enums import BracketState, ByeCredit
from ..models.participant import Participant
from ..models.tournament import Tournament
from ..operations import add_participant
from ..utils.validation import validate_participants
from .corrections import disturbed_phases
from .wiring import find_phase, guard_tournament_ended

__all__ = ["enter_participant"]


def enter_participant(
    t: Tournament,
    phase_id: str,
    participant: Participant,
    *,
    group: int | None = None,
    bye_credit: ByeCredit | str | None = None,
    against: Any | None = None,
    audit: Audit | None = None,
) -> Tournament:
    """Enter somebody into a phase under way: a late arrival, or an entrant who isn't in it.

    Works like :func:`~pybracket.add_participant`, which says what each format can take, and adds
    a newcomer to the tournament too, so they can qualify for what comes next. ``group`` is the
    pool (or a league's division) to join, by default the smallest. In a later phase they are the
    lowest seed, and in the first they keep their own.
    """
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    if not phase.brackets or phase.state is BracketState.DRAFT:
        raise BracketStateError(
            f"Phase {phase_id!r} hasn't been published. Draft it with new_seed_order= to add "
            "somebody to it."
        )
    known = next((p for p in t.participants if p.id == participant.id), None)
    if known is not None and known.withdrawn:
        raise ValidationError(f"Participant {participant.id!r} has withdrawn from this tournament.")
    if any(p.id == participant.id for b in phase.brackets for p in b.participants):
        raise ValidationError(f"Participant {participant.id!r} is already in phase {phase_id!r}.")

    new = copy.deepcopy(t)
    if known is None:
        validate_participants([*t.participants, participant])
        new.participants.append(copy.deepcopy(participant))
    brackets = find_phase(new, phase_id).brackets
    league = phase.format == "league"
    if group is None:
        playing = [sum(not p.withdrawn for p in b.participants) for b in brackets]
        chosen = min(range(len(brackets)), key=lambda i: (playing[i], -i))
    else:
        chosen = 0 if league else group
        if not 0 <= chosen < len(brackets):
            raise ValidationError(f"Phase {phase_id!r} has no group {group}.")
    entrant = known or participant
    if phase.entrants is not None:
        lowest = max(p.seed for b in brackets for p in b.participants)
        entrant = replace(entrant, seed=lowest + 1, stats=dict(entrant.stats))
    brackets[chosen] = add_participant(
        brackets[chosen], entrant, bye_credit, audit,
        division=group if league else None, against=against,
    )
    if blocked := disturbed_phases(t, new, phase_id):
        raise BracketStateError(
            f"Phase(s) {blocked} were already built from phase {phase_id!r}; "
            "revert_phase them first."
        )
    record(new, "enter_participant", target=participant.id,
           data={"phase": phase_id, "group": group if league else chosen}, audit=audit)
    return new
