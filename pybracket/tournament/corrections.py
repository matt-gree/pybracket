"""Changing what already happened in a phase, without silently breaking the phases built on it."""

from __future__ import annotations

import copy
from typing import Any

from ..advancement.engine import (
    UnwindSignal,
    edit_game,
    edit_result,
    guard_stale_swiss,
    unwind_result,
)
from ..advancement.queries import get_match
from ..errors import BracketStateError, ParticipantNotFoundError, ValidationError
from ..events import record
from ..formats.swiss import edit_swiss_result, unwind_swiss_result
from ..models.audit import Audit
from ..models.enums import AdvancementType, SwissEditPolicy, WithdrawalPolicy
from ..models.tournament import Phase, Tournament
from ..withdrawal import withdraw
from .wiring import all_brackets_complete, find_phase, resolve_entrants

__all__ = [
    "dependent_phases",
    "edit_changes_advancement",
    "edit_phase_result",
    "unwind_phase_result",
    "withdraw_participant",
    "withdrawal_changes_advancement",
]


# --------------------------------------------------------------------------------------
# Cross-phase edit / unwind gate (MULTISTAGE_DESIGN.md §11)
# --------------------------------------------------------------------------------------


def _referencing_phases(t: Tournament, phase_id: str) -> list[Phase]:
    """Phases whose entrants directly reference ``phase_id``."""
    return [
        p
        for p in t.phases
        if p.entrants is not None and any(s.phase == phase_id for s in p.entrants.sources)
    ]


def _is_live(phase: Phase) -> bool:
    """A phase is live once its bracket(s) have been built (drafted/published/complete)."""
    return bool(phase.brackets)


def dependent_phases(
    t: Tournament, phase_id: str, *, transitive: bool = False, live_only: bool = False
) -> list[str]:
    """Ids of phases that draw (directly, or transitively) from ``phase_id``."""
    order = {p.id: i for i, p in enumerate(t.phases)}
    collected: set[str] = set()
    queue = [p.id for p in _referencing_phases(t, phase_id)]
    while queue:
        cur = queue.pop()
        if cur in collected:
            continue
        collected.add(cur)
        if transitive:
            queue.extend(p.id for p in _referencing_phases(t, cur))
    if live_only:
        collected = {pid for pid in collected if _is_live(find_phase(t, pid))}
    return sorted(collected, key=lambda pid: order[pid])


def _live_downstream(t: Tournament, roots: list[str]) -> list[str]:
    """Roots plus everything transitively below them that is live (the revert set)."""
    order = {p.id: i for i, p in enumerate(t.phases)}
    collected: set[str] = set()
    seen: set[str] = set()
    queue = list(roots)
    while queue:
        cur = queue.pop()
        if cur in seen:
            continue
        seen.add(cur)
        if _is_live(find_phase(t, cur)):
            collected.add(cur)
        queue.extend(p.id for p in _referencing_phases(t, cur))
    return sorted(collected, key=lambda pid: order[pid])


def _resolved_ids(t: Tournament, phase: Phase) -> list[Any]:
    assert phase.entrants is not None
    seed_order, _ = resolve_entrants(t, phase.entrants, preview=False)
    return [p.id for p in seed_order]


_PHASE_SWISS_REMEDY = (
    "Pass swiss_policy= (a SwissEditPolicy) to say what should happen to them; "
    "swiss_edit_impact() on the phase bracket previews each choice."
)


def _apply_edit(
    t: Tournament,
    phase_id: str,
    match_id: int,
    new_winner_id: Any,
    group: int,
    advancement_type: AdvancementType | str | None,
    metadata: dict[str, Any] | None,
    stats: dict[str, Any] | None,
    game: int | None,
    swiss_policy: SwissEditPolicy | str | None = None,
    audit: Audit | None = None,
) -> tuple[Tournament, list[UnwindSignal]]:
    new_t = copy.deepcopy(t)
    phase = find_phase(new_t, phase_id)
    if group >= len(phase.brackets):
        raise ValidationError(f"Phase {phase_id!r} has no group {group}.")
    bracket = phase.brackets[group]
    if game is not None:
        phase.brackets[group], signals = edit_game(
            bracket, match_id, game, new_winner_id, stats=stats, metadata=metadata, audit=audit
        )
    elif bracket.format == "swiss" and swiss_policy is not None:
        phase.brackets[group], signals = edit_swiss_result(
            bracket, match_id, new_winner_id, swiss_policy,
            advancement_type or AdvancementType.RESULT, metadata, stats, audit=audit,
        )
    else:
        m = get_match(bracket, match_id)
        if m is not None and m.winner_id != new_winner_id:
            guard_stale_swiss(bracket, match_id, _PHASE_SWISS_REMEDY)
        phase.brackets[group], signals = edit_result(
            bracket, match_id, new_winner_id, advancement_type, metadata, stats, audit=audit
        )
    return new_t, signals


def edit_changes_advancement(
    t: Tournament,
    phase_id: str,
    match_id: int,
    new_winner_id: Any,
    *,
    group: int = 0,
    advancement_type: AdvancementType | str | None = None,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    game: int | None = None,
    swiss_policy: SwissEditPolicy | str | None = None,
) -> list[str]:
    """Live dependent phases that this edit would invalidate (empty = safe to apply).

    Recomputes each live dependent's resolved qualifiers/seeding before and after the edit; a
    dependent is invalidated only if a different participant qualifies or a qualifier's seed
    changes. If the edit leaves the source incomplete, every live dependent is invalidated.

    ``swiss_policy`` must match the one the real edit will use: on a Swiss phase whose later
    rounds are already paired, the policy decides what those rounds become, and therefore who
    ends up qualifying.
    """
    src = find_phase(t, phase_id)
    live_direct = [p for p in _referencing_phases(t, phase_id) if _is_live(p)]
    if not live_direct:
        return []
    if not all_brackets_complete(src):
        return _live_downstream(t, [p.id for p in live_direct])

    before = {p.id: _resolved_ids(t, p) for p in live_direct}
    new_t, _ = _apply_edit(
        t, phase_id, match_id, new_winner_id, group, advancement_type, metadata, stats, game,
        swiss_policy,
    )
    if not all_brackets_complete(find_phase(new_t, phase_id)):
        return _live_downstream(t, [p.id for p in live_direct])

    changed = [
        pid for pid in before if before[pid] != _resolved_ids(new_t, find_phase(new_t, pid))
    ]
    return _live_downstream(t, changed)


def edit_phase_result(
    t: Tournament,
    phase_id: str,
    match_id: int,
    new_winner_id: Any,
    *,
    group: int = 0,
    advancement_type: AdvancementType | str | None = None,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    game: int | None = None,
    swiss_policy: SwissEditPolicy | str | None = None,
    audit: Audit | None = None,
) -> Tournament:
    """Correct a reported result in a phase, guarded against silently invalidating live
    downstream play. Works like :func:`~pybracket.edit_result`, so a correction that keeps the
    winner leaves the rest of the phase alone. For one game of a series pass ``game``, its number,
    with that game's winner.

    If the correction changes who advances (or a qualifier's seed) into any live dependent
    phase, this raises and names the phases to ``revert_phase`` first — the TO's explicit
    teardown. A correction that only reorders non-qualifiers, or is otherwise advancement-neutral,
    is applied with dependents left intact. The new result must keep the source phase complete.

    Editing a Swiss phase whose later rounds are already paired requires ``swiss_policy``: those
    pairings came from the standings this result feeds, and the library will not pick for you.
    Use :func:`~pybracket.edit_swiss_result` directly if you need the resulting signals.
    """
    blocked = edit_changes_advancement(
        t, phase_id, match_id, new_winner_id,
        group=group, advancement_type=advancement_type, metadata=metadata, stats=stats, game=game,
        swiss_policy=swiss_policy,
    )
    if blocked:
        raise BracketStateError(
            f"Editing match {match_id} in phase {phase_id!r} changes who advances; "
            f"revert_phase {blocked} first, then retry."
        )
    new_t, _ = _apply_edit(
        t, phase_id, match_id, new_winner_id, group, advancement_type, metadata, stats, game,
        swiss_policy, audit,
    )
    record(new_t, "edit_phase_result", target=phase_id,
           data={"group": group, "match_id": match_id, "new_winner_id": new_winner_id,
                 **({"game_number": game} if game is not None else {})},
           audit=audit)
    return new_t


def unwind_phase_result(
    t: Tournament,
    phase_id: str,
    match_id: int,
    *,
    group: int = 0,
    swiss_policy: SwissEditPolicy | str | None = None,
    audit: Audit | None = None,
) -> tuple[Tournament, list[UnwindSignal]]:
    """Unwind a reported result in a phase, leaving it incomplete.

    Refused while any dependent phase is live, because an unwind makes the source incomplete and
    strands anything drafted from it. ``revert_phase`` those dependents first, or use
    :func:`edit_phase_result` when the corrected result does not change who advances.

    Unwinding in a Swiss phase whose later rounds are already paired requires ``swiss_policy``:
    those pairings came from the standings this result feeds.
    """
    live = dependent_phases(t, phase_id, live_only=True)
    if live:
        blocked = dependent_phases(t, phase_id, transitive=True, live_only=True)
        raise BracketStateError(
            f"Cannot unwind a result in phase {phase_id!r} while dependent phase(s) {blocked} "
            "are live. revert_phase them first, or use edit_phase_result if the corrected "
            "result does not change who advances."
        )
    new_t = copy.deepcopy(t)
    phase = find_phase(new_t, phase_id)
    if group >= len(phase.brackets):
        raise ValidationError(f"Phase {phase_id!r} has no group {group}.")
    bracket = phase.brackets[group]
    if bracket.format == "swiss" and swiss_policy is not None:
        phase.brackets[group], signals = unwind_swiss_result(
            bracket, match_id, swiss_policy, audit=audit
        )
    else:
        guard_stale_swiss(bracket, match_id, _PHASE_SWISS_REMEDY)
        phase.brackets[group], signals = unwind_result(bracket, match_id, audit=audit)
    record(new_t, "unwind_phase_result", target=phase_id,
           data={"group": group, "match_id": match_id}, audit=audit)
    return new_t, signals


# --------------------------------------------------------------------------------------
# Withdrawal (WITHDRAWAL_DESIGN.md — multi-stage)
# --------------------------------------------------------------------------------------


def _holds(phase: Phase, participant_id: Any) -> bool:
    return any(
        p.id == participant_id for b in phase.brackets for p in b.participants
    )


def _apply_withdrawal(
    t: Tournament,
    participant_id: Any,
    policy: WithdrawalPolicy,
    stats: dict[str, Any] | None,
    audit: Audit | None,
) -> tuple[Tournament, list[UnwindSignal]]:
    """Mark the entry and apply the policy to every built bracket holding them. No gate, no
    tournament-level event — the caller of this owns both."""
    new_t = copy.deepcopy(t)
    signals: list[UnwindSignal] = []
    for phase in new_t.phases:
        for i, bracket in enumerate(phase.brackets):
            if not any(p.id == participant_id for p in bracket.participants):
                continue
            # The public bracket-level withdraw, deliberately: the phase's bracket records the
            # work in *its* log while the tournament records the decision in its own. Different
            # logs, so this is not the composition trap — and it is what lets reinstate() find
            # the withdrawal on the bracket it happened to.
            phase.brackets[i], sig = withdraw(
                bracket, participant_id, policy, stats=stats, audit=audit
            )
            signals.extend(sig)
    next(p for p in new_t.participants if p.id == participant_id).withdrawn = True
    return new_t, signals


def withdrawal_changes_advancement(t: Tournament, participant_id: Any) -> list[str]:
    """Live phases a withdrawal would invalidate (empty = safe to apply).

    Being *in* one is the only way, which is worth arguing rather than asserting, because the
    obvious worry does not survive contact: ``FORFEIT_REMAINING`` hands every remaining opponent a
    free win, so surely it can reorder the table a downstream phase drew from and invalidate a
    bracket that never held the departing team? It cannot. ``draft_phase`` refuses until every
    source phase is *complete*, and a complete phase has no unplayed matches — so by the time a
    dependent is live, a withdrawal has nothing left to forfeit there and can only change who is a
    member. Hence no before/after re-resolve here, unlike :func:`edit_changes_advancement`, where
    an edit really can move a complete source's ranks.

    A preview is live but is built from placeholders, so it holds no real entrant and is never
    invalidated — it is provisional by construction, and its own re-draft resolves it.
    """
    live = [
        p
        for p in t.phases
        if p.entrants is not None and _is_live(p) and _holds(p, participant_id)
    ]
    return _live_downstream(t, [p.id for p in live])


def withdraw_participant(
    t: Tournament,
    participant_id: Any,
    policy: WithdrawalPolicy | str,
    *,
    stats: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> tuple[Tournament, list[UnwindSignal]]:
    """Withdraw a participant from a tournament, applying ``policy`` to the phase in flight.

    Marks the entry in ``t.participants`` and applies the policy to every built bracket holding
    them, so the phase being played can finish. Later phases are not rebuilt here: when they are
    drafted, the departing participant no longer qualifies and the next finisher is promoted into
    their slot — as a ``DRAFT``, which the TO reviews and can reorder with
    ``draft_phase(..., new_seed_order=[...])``. Promotion is a proposal, not a fait accompli.

    Guarded like :func:`edit_phase_result`: if the withdrawal would invalidate a phase that is
    already live, this raises and names the phases to ``revert_phase`` first. Silently rebuilding
    a bracket people are playing in is the thing this library exists not to do. Preview the gate
    with :func:`withdrawal_changes_advancement`.
    """
    policy = WithdrawalPolicy.coerce(policy)
    p = next((x for x in t.participants if x.id == participant_id), None)
    if p is None:
        raise ParticipantNotFoundError(
            f"Participant {participant_id!r} is not in this tournament.",
            participant_id=participant_id,
        )
    if p.withdrawn:
        raise BracketStateError(f"Participant {participant_id!r} has already withdrawn.")

    blocked = withdrawal_changes_advancement(t, participant_id)
    if blocked:
        raise BracketStateError(
            f"Withdrawing {participant_id!r} changes who advances into live phase(s) {blocked}; "
            f"revert_phase them first, then retry."
        )

    new_t, signals = _apply_withdrawal(t, participant_id, policy, stats, audit)
    record(new_t, "withdraw_participant", target=participant_id,
           data={"policy": policy.value,
                 "phases": [p.id for p in t.phases if _holds(p, participant_id)]},
           audit=audit)
    return new_t, signals
