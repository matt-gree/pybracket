"""Ending a phase, or the whole event, before it is finished, and taking that back."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

from ..advancement.queries import is_complete
from ..ending import end_bracket, resume_bracket
from ..errors import BracketStateError, ParticipantNotFoundError, ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.enums import STANDINGS_FORMATS, BracketState, SettlePolicy
from ..models.tournament import Phase, Tournament
from .corrections import disturbed_phases
from .qualifying import awaiting_ids
from .wiring import find_phase, guard_tournament_ended

__all__ = ["end_phase", "end_tournament", "resume_phase", "resume_tournament"]


def end_phase(
    t: Tournament,
    phase_id: str,
    winner_id: Any | None = None,
    *,
    group: int | None = None,
    settle: SettlePolicy | str = SettlePolicy.TOTAL,
    no_shows: Iterable[Any] | None = None,
    audit: Audit | None = None,
) -> Tournament:
    """End a phase with matches still to play, so the next one can be drafted from it.

    Pools running late, say. Every unfinished group is ended, or just ``group``, each as
    :func:`~pybracket.end_bracket` describes: ``settle`` and ``no_shows`` say how to rank a pool
    whose players played different numbers of matches, and ``winner_id`` names the winner of an
    elimination (one bracket at a time). ``no_shows`` can list players from any of the groups.

    A finished pool is left alone unless you name it with ``group``: somebody who withdrew can
    leave a finished table uneven too.

    With a later phase already open for the pools that finished (``draft_phase(..., early=True)``),
    call ``fill_phase`` on it afterwards to seat the rest.

    :func:`resume_phase` undoes it, until a later phase has been drafted from the result.
    """
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    if not _under_way(phase):
        raise BracketStateError(f"Phase {phase_id!r} hasn't started, so there is nothing to end.")
    policy = SettlePolicy.coerce(settle)
    absent = None if no_shows is None else set(no_shows)
    settling = policy is not SettlePolicy.TOTAL or absent is not None
    groups = _groups(phase, group)
    if group is None or not settling:
        groups = [i for i in groups if not is_complete(phase.brackets[i])]
    if not groups:
        raise BracketStateError(f"Phase {phase_id!r} is already complete.")
    if awaiting_ids(phase):
        raise BracketStateError(
            f"Phase {phase_id!r} is still waiting for players. End the groups they come from "
            "and fill_phase it first."
        )
    ids = [{p.id for p in b.participants} for b in phase.brackets]
    if absent is not None and (unknown := absent.difference(*(ids[i] for i in groups))):
        raise ParticipantNotFoundError(
            f"no_shows {sorted(unknown, key=repr)} are not in the groups being ended.",
            participant_ids=sorted(unknown, key=repr),
        )
    if winner_id is not None and len(groups) > 1:
        raise ValidationError(f"winner_id needs group=: groups {groups} are all unfinished.")
    new = copy.deepcopy(t)
    brackets = find_phase(new, phase_id).brackets
    for i in groups:
        brackets[i] = end_bracket(
            brackets[i], winner_id, settle=policy,
            no_shows=None if absent is None else absent & ids[i], audit=audit,
        )
    _require_not_disturbing(t, new, phase_id)
    record(new, "end_phase", target=phase_id,
           data={"groups": groups, "winner_id": winner_id, "settle": policy.value}, audit=audit)
    return new


def resume_phase(
    t: Tournament, phase_id: str, *, group: int | None = None, audit: Audit | None = None
) -> Tournament:
    """Undo :func:`end_phase`, for every group that was ended early or just ``group``.

    Refused while a later phase holds anyone from those groups: ``revert_phase`` that first.
    """
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    groups = [i for i in _groups(phase, group) if "ended" in phase.brackets[i].config]
    if not groups:
        raise BracketStateError(f"Phase {phase_id!r} was not ended early, so it can't be resumed.")
    new = copy.deepcopy(t)
    brackets = find_phase(new, phase_id).brackets
    for i in groups:
        brackets[i] = resume_bracket(brackets[i], audit=audit)
    _require_not_disturbing(t, new, phase_id)
    record(new, "resume_phase", target=phase_id, data={"groups": groups}, audit=audit)
    return new


def end_tournament(
    t: Tournament,
    *,
    settle: SettlePolicy | str = SettlePolicy.TOTAL,
    audit: Audit | None = None,
) -> Tournament:
    """End the whole event where it stands. ``tournament_placements`` then ranks everyone.

    Phases under way are ended as by :func:`end_phase`, and phases that never started are skipped:
    if the playoffs weren't played, the pools decide. ``settle`` applies to every table still
    unfinished. To name the winner of an unfinished
    elimination, call ``end_phase(t, phase_id, winner_id)`` first. If every phase is then
    complete, the event is over and there is nothing left to end.

    :func:`resume_tournament` undoes it.
    """
    guard_tournament_ended(t)
    policy = SettlePolicy.coerce(settle)
    open_ = [
        (phase.id, i)
        for phase in t.phases
        if _under_way(phase)
        for i, b in enumerate(phase.brackets)
        if not is_complete(b)
    ]
    skipped = [phase.id for phase in t.phases if not _under_way(phase)]
    if not open_ and not skipped:
        raise BracketStateError("Every phase is already complete.")
    for phase_id, i in open_:
        if "ended" in find_phase(t, phase_id).brackets[i].config:
            raise BracketStateError(
                f"Phase {phase_id!r} group {i} has tiebreak matches still to play. Finish them, or "
                "cancel_tiebreak() first."
            )
    new = copy.deepcopy(t)
    for phase_id, i in open_:
        brackets = find_phase(new, phase_id).brackets
        tabled = brackets[i].format in STANDINGS_FORMATS
        brackets[i] = end_bracket(
            brackets[i], settle=policy if tabled else SettlePolicy.TOTAL, audit=audit
        )
    new.config["ended"] = {"brackets": [[phase_id, i] for phase_id, i in open_]}
    record(new, "end_tournament", data={"skipped": skipped, **new.config["ended"]}, audit=audit)
    return new


def resume_tournament(t: Tournament, *, audit: Audit | None = None) -> Tournament:
    """Undo :func:`end_tournament`. A phase that had been ended on its own before stays ended."""
    if "ended" not in t.config:
        raise BracketStateError("This tournament was not ended early, so it can't be resumed.")
    new = copy.deepcopy(t)
    for phase_id, i in new.config.pop("ended")["brackets"]:
        brackets = find_phase(new, phase_id).brackets
        brackets[i] = resume_bracket(brackets[i], audit=audit)
    record(new, "resume_tournament", audit=audit)
    return new


def _require_not_disturbing(before: Tournament, after: Tournament, phase_id: str) -> None:
    if blocked := disturbed_phases(before, after, phase_id):
        raise BracketStateError(
            f"Phase(s) {blocked} were built from phase {phase_id!r}; revert_phase them first."
        )


def _under_way(phase: Phase) -> bool:
    return bool(phase.brackets) and phase.state is not BracketState.DRAFT


def _groups(phase: Phase, group: int | None) -> list[int]:
    if group is None:
        return list(range(len(phase.brackets)))
    if not 0 <= group < len(phase.brackets):
        raise ValidationError(f"Phase {phase.id!r} has no group {group}.")
    return [group]
