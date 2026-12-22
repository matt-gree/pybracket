"""Building a tournament's phases and moving each from draft to live."""

from __future__ import annotations

import copy
from functools import partial
from typing import Any

from ..advancement.engine import open_for_play
from ..errors import BracketStateError, ParticipantNotFoundError, ValidationError
from ..events import record
from ..formats.registry import build, phase_config
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import BracketState
from ..models.participant import Participant
from ..models.tournament import Phase, PhaseSpec, Tournament
from ..seeding.pool_seeding import repair_first_round, snake_pool_assignment
from ..utils.validation import validate_participants
from .wiring import find_phase, guard_tournament_ended, is_phase_draftable, resolve_entrants

__all__ = [
    "generate_tournament",
    "draft_phase",
    "preview_phase",
    "publish_phase",
    "revert_phase",
    "advance_phase",
]


# --------------------------------------------------------------------------------------
# Bracket construction
# --------------------------------------------------------------------------------------


def _reseed(order: list[Participant]) -> list[Participant]:
    """Fresh participants seeded 1..N in the given order, deduped by id."""
    seen: set[Any] = set()
    out: list[Participant] = []
    n = 1
    for p in order:
        if p.id in seen:
            continue
        seen.add(p.id)
        out.append(
            Participant(
                id=p.id, seed=n, name=p.name, stats=dict(p.stats), withdrawn=p.withdrawn
            )
        )
        n += 1
    return out


def _stamp_origin(b: Bracket, phase: Phase, group: int, audit: Audit | None) -> None:
    """Give a phase's bracket the one true origin event: the tournament built it.

    Whatever the build path recorded is discarded first: some builders record a ``generate_*``
    event, which would claim a caller generated this bracket. Nobody did, the tournament built the
    phase, so every format gets the same ``phase_build`` naming the phase and group.
    """
    b.events = []
    b.seq = 0
    record(b, "phase_build", target=phase.id,
           data={"group": group, "format": phase.format}, audit=audit)


def _build_brackets(
    seed_order: list[Participant],
    ranked_by_source: list[list[Participant]],
    phase: Phase,
    state: BracketState,
    *,
    repair: bool,
    audit: Audit | None = None,
) -> list[Bracket]:
    reseeded = _reseed(seed_order)
    if len(reseeded) < 2:
        raise ValidationError(
            f"Phase {phase.id!r} resolved to {len(reseeded)} entrants; need at least 2."
        )
    if phase.format == "league":
        # A league owns its own divisions internally (one bracket), so cross-division games can
        # exist; ``groups`` is the division count, not a request for separate per-group brackets.
        brackets = [build("league", reseeded, phase.config, state=state, divisions=phase.groups)]
    elif phase.groups > 1:
        brackets = [
            build(phase.format, group, phase.config, state=state, pool_index=i)
            for i, group in enumerate(snake_pool_assignment(reseeded, phase.groups))
        ]
    else:
        arrange = None
        if repair and len(ranked_by_source) > 1:
            arrange = partial(repair_first_round, ranked_by_pool=ranked_by_source)
        brackets = [build(phase.format, reseeded, phase.config, state=state, arrange=arrange)]
    for i, b in enumerate(brackets):
        _stamp_origin(b, phase, i, audit)
    return brackets


# --------------------------------------------------------------------------------------
# Generation and lifecycle
# --------------------------------------------------------------------------------------


def generate_tournament(
    participants: list[Participant],
    phases: list[PhaseSpec],
    *,
    audit: Audit | None = None,
) -> Tournament:
    """Build a multi-stage tournament. Phase 0 is seeded live from ``participants`` and
    published; every later phase carries its wiring but stays empty/``DRAFT`` until draftable.
    """
    validate_participants(participants)
    if not phases:
        raise ValidationError("A tournament needs at least one phase.")

    ids = [s.id for s in phases]
    if len(set(ids)) != len(ids):
        raise ValidationError("Phase ids must be unique.")

    seen: set[str] = set()
    built: list[Phase] = []
    for i, spec in enumerate(phases):
        if spec.groups < 1:
            raise ValidationError(f"Phase {spec.id!r}: groups must be >= 1.")
        if spec.format == "league" and "divisions" in spec.config:
            raise ValidationError(
                f"Phase {spec.id!r}: a league phase's divisions are its groups — "
                "pass PhaseSpec(..., groups=N), not config['divisions']."
            )
        try:
            config = phase_config(spec.format, spec.config)
        except ValidationError as exc:
            raise ValidationError(f"Phase {spec.id!r}: {exc}") from None
        if spec.entrants is None:
            if i != 0:
                raise ValidationError(
                    f"Phase {spec.id!r}: only the first phase may seed from the field."
                )
            field = sorted(participants, key=lambda p: p.seed)
            phase = Phase(
                id=spec.id, format=spec.format, config=config,
                entrants=None, groups=spec.groups,
                group_assignment=spec.group_assignment,
                brackets=[], state=BracketState.PUBLISHED,
            )
            phase.brackets = _build_brackets(
                field, [field], phase, BracketState.PUBLISHED, repair=False, audit=audit
            )
        else:
            for ref in spec.entrants.sources:
                if ref.phase not in seen:
                    raise ValidationError(
                        f"Phase {spec.id!r} references {ref.phase!r}, which is not an "
                        "earlier phase."
                    )
            phase = Phase(
                id=spec.id, format=spec.format, config=config,
                entrants=spec.entrants, groups=spec.groups,
                group_assignment=spec.group_assignment,
                brackets=[], state=BracketState.DRAFT,
            )
        seen.add(spec.id)
        built.append(phase)

    t = Tournament(phases=built, participants=copy.deepcopy(list(participants)), config={})
    record(t, "generate_tournament", data={"phases": ids}, audit=audit)
    return t


def _with_phase(t: Tournament, phase_id: str, builder: Any) -> Tournament:
    """Return a deep copy of ``t`` with ``builder(phase)`` applied to the named phase."""
    new = copy.deepcopy(t)
    builder(find_phase(new, phase_id))
    return new


def draft_phase(
    t: Tournament,
    phase_id: str,
    new_seed_order: list[Any] | None = None,
    *,
    audit: Audit | None = None,
) -> Tournament:
    """Resolve a phase's entrants from finished upstream results and build it in ``DRAFT``.

    The bracket(s) are fully built and settled but left ``DRAFT`` so the TO can review (and,
    via ``new_seed_order`` — a list of participant ids, seed 1 first — change it) before
    publishing. Requires every source phase to be complete.

    ``new_seed_order`` is the whole entry list. It can leave a qualifier out, or put in anyone in
    the tournament who didn't qualify. Drafting again replaces the draft.
    """
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    if phase.entrants is None:
        raise ValidationError(f"Phase {phase_id!r} is the field phase; it is not drafted.")
    if not is_phase_draftable(t, phase_id):
        raise BracketStateError(
            f"Phase {phase_id!r} is not draftable: its source phases are not all complete."
        )

    seed_order, ranked_by_source = resolve_entrants(t, phase.entrants, preview=False)
    repair = phase.entrants.seeding == "snake"
    if new_seed_order is not None:
        seed_order = _named_entrants(t, new_seed_order)
        ranked_by_source = [seed_order]
        repair = False

    brackets = _build_brackets(seed_order, ranked_by_source, phase, BracketState.DRAFT,
                               repair=repair, audit=audit)

    def apply(p: Phase) -> None:
        p.brackets = brackets
        p.state = BracketState.DRAFT

    new = _with_phase(t, phase_id, apply)
    record(new, "draft_phase", target=phase_id,
           data={"seed_order": [p.id for p in seed_order],
                 "manual": new_seed_order is not None},
           audit=audit)
    return new


def _named_entrants(t: Tournament, ids: list[Any]) -> list[Participant]:
    by_id = {p.id: p for p in t.participants}
    if unknown := [pid for pid in ids if pid not in by_id]:
        raise ParticipantNotFoundError(
            f"new_seed_order {unknown!r} are not in this tournament.", participant_ids=unknown
        )
    if gone := [pid for pid in ids if by_id[pid].withdrawn]:
        raise ValidationError(f"new_seed_order {gone!r} have withdrawn; reinstate() them first.")
    return [by_id[pid] for pid in ids]


def preview_phase(
    t: Tournament, phase_id: str, *, audit: Audit | None = None
) -> Tournament:
    """Build a preliminary ``DRAFT`` for a phase using placeholder qualifiers, before its
    sources have finished. Each bracket is flagged ``config["preview"] = True``."""
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    if phase.entrants is None:
        raise ValidationError(f"Phase {phase_id!r} is the field phase; nothing to preview.")

    seed_order, ranked_by_source = resolve_entrants(t, phase.entrants, preview=True)
    repair = phase.entrants.seeding == "snake"
    brackets = _build_brackets(seed_order, ranked_by_source, phase, BracketState.DRAFT,
                               repair=repair, audit=audit)
    for b in brackets:
        b.config["preview"] = True

    def apply(p: Phase) -> None:
        p.brackets = brackets
        p.state = BracketState.DRAFT

    new = _with_phase(t, phase_id, apply)
    record(new, "preview_phase", target=phase_id, audit=audit)
    return new


def publish_phase(
    t: Tournament, phase_id: str, *, audit: Audit | None = None
) -> Tournament:
    """Flip a ``DRAFT`` phase to ``PUBLISHED``, re-settling its bracket(s) for play."""
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    if phase.state is not BracketState.DRAFT or not phase.brackets:
        raise BracketStateError(f"Phase {phase_id!r} must be a built DRAFT to publish.")
    if any(b.config.get("preview") for b in phase.brackets):
        raise BracketStateError(
            f"Phase {phase_id!r} holds a preview; call draft_phase before publishing."
        )

    def apply(p: Phase) -> None:
        for b in p.brackets:
            open_for_play(b)
        p.state = BracketState.PUBLISHED

    new = _with_phase(t, phase_id, apply)
    record(new, "publish_phase", target=phase_id, audit=audit)
    return new


def revert_phase(
    t: Tournament, phase_id: str, *, audit: Audit | None = None
) -> Tournament:
    """Tear a downstream phase back to empty/``DRAFT`` (the explicit teardown valve used
    before unwinding a completed upstream result that changes who advances).

    Note this discards the phase's brackets and their histories outright — the tournament log
    keeps the fact of the teardown, but a reverted phase's play is gone. Re-drafting builds fresh.
    """
    guard_tournament_ended(t)
    phase = find_phase(t, phase_id)
    if phase.entrants is None:
        raise ValidationError(f"Phase {phase_id!r} is the field phase; it cannot be reverted.")

    def apply(p: Phase) -> None:
        p.brackets = []
        p.state = BracketState.DRAFT

    new = _with_phase(t, phase_id, apply)
    record(new, "revert_phase", target=phase_id,
           data={"discarded_brackets": len(phase.brackets)}, audit=audit)
    return new


def advance_phase(
    t: Tournament,
    phase_id: str,
    new_seed_order: list[Any] | None = None,
    *,
    audit: Audit | None = None,
) -> Tournament:
    """Convenience: draft a phase from upstream results and publish it in one step.

    Records both acts, not one ``advance_phase`` act: this really is a draft and then a publish,
    and both are public operations the caller could have made separately. Collapsing them to one
    event would make two tournaments with identical boards compare unequal purely because of which
    convenience function built them.
    """
    return publish_phase(
        draft_phase(t, phase_id, new_seed_order, audit=audit), phase_id, audit=audit
    )
