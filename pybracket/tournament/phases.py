"""Building a tournament's phases and moving each from draft to live."""

from __future__ import annotations

import copy
from functools import partial
from typing import Any

from ..advancement.engine import fill_seats, open_for_play, settle_initial
from ..errors import (
    BracketStateError,
    CutoffTieError,
    ParticipantNotFoundError,
    ValidationError,
)
from ..events import record
from ..formats.league import reverse_fixtures
from ..formats.registry import build, phase_config
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import BracketState, TiePolicy
from ..models.participant import Participant
from ..models.tournament import ALL_PLACES, Phase, PhaseSpec, SlotRef, Tournament
from ..seeding.apart import keep_apart, seat_apart, seat_by_record
from ..seeding.pool_seeding import repair_first_round, snake_pool_assignment
from ..utils.validation import validate_participants
from .qualifying import Field, Source, awaiting_ids, resolve, seats_one_bracket
from .wiring import (
    check_table,
    find_phase,
    guard_tournament_ended,
    is_phase_draftable,
    split_table,
    table_phases,
)

__all__ = [
    "generate_tournament",
    "draft_phase",
    "fill_phase",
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
    phase: Phase,
    state: BracketState,
    *,
    avoid_rematches: Field | None = None,
    rosters: list[list[Any]] | None = None,
    audit: Audit | None = None,
) -> list[Bracket]:
    reseeded = _reseed(seed_order)
    if len(reseeded) < 2:
        raise ValidationError(
            f"Phase {phase.id!r} resolved to {len(reseeded)} entrants; need at least 2."
            + (f" {reseeded[0].id!r} earned every place in it, so they have won it already, or "
               "list who comes in instead with Qualification(spares=...)."
               if len(reseeded) == 1 and len(seed_order) > 1 else "")
        )
    if phase.format == "league":
        # A league owns its own divisions internally (one bracket), so cross-division games can
        # exist; ``groups`` is the division count, not a request for separate per-group brackets.
        brackets = [
            build("league", reseeded, phase.config, state=state, divisions=rosters or phase.groups)
        ]
    elif rosters:
        by_id = {p.id: p for p in reseeded}
        brackets = [
            build(phase.format, [by_id[pid] for pid in roster], phase.config, state=state,
                  pool_index=i)
            for i, roster in enumerate(rosters)
        ]
    elif phase.groups > 1:
        brackets = [
            build(phase.format, group, phase.config, state=state, pool_index=i)
            for i, group in enumerate(snake_pool_assignment(reseeded, phase.groups))
        ]
    else:
        arrange = None
        if avoid_rematches is not None:
            arrange = partial(
                repair_first_round,
                pool_of=avoid_rematches.pool_of, rank_of=avoid_rematches.rank_of,
            )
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
        groups, assignment = _grouping(spec, built)
        if spec.entrants is None:
            if i != 0:
                raise ValidationError(
                    f"Phase {spec.id!r}: only the first phase may seed from the field."
                )
            phase = Phase(
                id=spec.id, format=spec.format, config=config,
                entrants=None, groups=groups, group_assignment=assignment,
                brackets=[], state=BracketState.PUBLISHED,
            )
            by_seed = sorted(participants, key=lambda p: p.seed)
            phase.brackets = _build_brackets(
                by_seed, phase, BracketState.PUBLISHED, rosters=_rosters(None, phase, by_seed),
                audit=audit,
            )
        else:
            for ref in spec.entrants.refs:
                parts = [ref.phase] if ref.phase in seen else split_table(ref.phase)
                if not set(parts) <= seen or len(set(parts)) != len(parts):
                    raise ValidationError(
                        f"Phase {spec.id!r} references {ref.phase!r}, which is not an "
                        "earlier phase."
                    )
                if len(parts) > 1:
                    check_table(ref.phase, [p for p in built if p.id in parts])
            phase = Phase(
                id=spec.id, format=spec.format, config=config,
                entrants=spec.entrants, groups=groups, group_assignment=assignment,
                brackets=[], state=BracketState.DRAFT,
            )
        seen.add(spec.id)
        built.append(phase)

    t = Tournament(phases=built, participants=copy.deepcopy(list(participants)), config={})
    record(t, "generate_tournament", data={"phases": ids}, audit=audit)
    return t


def _grouping(spec: PhaseSpec, earlier: list[Phase]) -> tuple[int, str | list[list[Any]]]:
    """How many groups a phase has and how they are filled, checked."""
    chosen = spec.group_assignment
    if isinstance(chosen, str):
        if chosen not in ("snake", "same"):
            raise ValidationError(
                f"Phase {spec.id!r}: group_assignment is 'snake', 'same' or a list of rosters; "
                f"got {chosen!r}."
            )
        if chosen == "snake":
            return spec.groups, chosen
        if spec.entrants is None:
            raise ValidationError(f"Phase {spec.id!r}: the first phase has no groups to keep.")
        ids = {p.id for p in earlier}
        from_ids = {
            part for ref in spec.entrants.refs
            for part in ([ref.phase] if ref.phase in ids else split_table(ref.phase))
        }
        counts = {p.groups for p in earlier if p.id in from_ids}
        if len(counts) != 1:
            raise ValidationError(
                f"Phase {spec.id!r} can't keep its groups: the phases it draws from have "
                f"{sorted(counts)} groups."
            )
        [count] = counts
        made = "same"
    else:
        rosters = [list(roster) for roster in chosen]
        listed = [pid for roster in rosters for pid in roster]
        if twice := sorted({pid for pid in listed if listed.count(pid) > 1}, key=str):
            raise ValidationError(f"Phase {spec.id!r}: {twice!r} are in more than one group.")
        count, made = len(rosters), rosters  # type: ignore[assignment]
    if spec.groups not in (1, count):
        raise ValidationError(
            f"Phase {spec.id!r} has groups={spec.groups}, but its group_assignment makes {count}."
        )
    return count, made


def _rosters(
    t: Tournament | None, phase: Phase, entrants: list[Participant]
) -> list[list[Any]] | None:
    """Who goes in which group, best seed first, or ``None`` to deal them out by seed."""
    if phase.group_assignment == "snake":
        return None
    group_of: dict[Any, int] = {}
    if isinstance(phase.group_assignment, list):
        group_of = {pid: g for g, roster in enumerate(phase.group_assignment) for pid in roster}
    elif t is not None and phase.entrants is not None:
        for phase_id in {ref.phase: None for ref in phase.entrants.refs}:
            source = Source(t, phase_id)
            for g in range(source.group_count):
                for pid in source.members(g):
                    if group_of.setdefault(pid, g) != g:
                        raise ValidationError(
                            f"Phase {phase.id!r} can't keep its groups: {pid!r} was in different "
                            "ones."
                        )
    if lost := [p.id for p in entrants if p.id not in group_of]:
        raise ValidationError(f"Phase {phase.id!r} has no group for {lost!r}.")
    return [[p.id for p in entrants if group_of[p.id] == g] for g in range(phase.groups)]


def _first_half(t: Tournament, phase: Phase) -> Bracket | None:
    """The league this one plays over again, for the second half of a split season."""
    assert phase.entrants is not None
    sources = {ref.phase for ref in phase.entrants.refs}
    if phase.format != "league" or phase.group_assignment != "same" or len(sources) != 1:
        return None
    first = table_phases(t, sources.pop())[-1]
    same = first.format == "league" and first.config == phase.config
    return first.brackets[0] if same else None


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
    ties: TiePolicy | str = TiePolicy.REFUSE,
    early: bool = False,
    audit: Audit | None = None,
) -> Tournament:
    """Resolve a phase's entrants from finished upstream results and build it in ``DRAFT``.

    The bracket(s) are fully built and settled but left ``DRAFT`` so the TO can review (and,
    via ``new_seed_order``, a list of participant ids, seed 1 first, change it) before
    publishing. Drafting again replaces the draft. A phase already published is never replaced:
    ``revert_phase`` it first, which discards what was played.

    **Ties.** Players nothing could separate, where only some of them go through, raise a
    :class:`~pybracket.CutoffTieError` naming them. Settle it with ``break_tie``, a
    ``play_tiebreak`` or another tiebreaker, or pass ``ties="seed"`` to let the better seeds in.

    **Pool by pool.** Every source phase has to be complete, unless ``early``. The bracket is
    then laid out with whoever has qualified so far, the rest named by the finish they stand for
    ("pools G1#2"). A match with both its players can be played once the phase is published.
    Call :func:`fill_phase` as each pool finishes to seat its players. A tie holds only the seats
    it affects, so it doesn't raise.

    ``new_seed_order`` is the whole entry list. It can leave a qualifier out, or put in anyone in
    the tournament who didn't qualify.
    """
    guard_tournament_ended(t)
    policy = TiePolicy.coerce(ties)
    phase = _undecided_phase(t, phase_id, "drafted")
    if early and new_seed_order is not None:
        raise ValidationError(
            "new_seed_order names every entrant, so it can't be used with early=True."
        )
    if not early and not is_phase_draftable(t, phase_id):
        raise BracketStateError(
            f"Phase {phase_id!r} is not draftable: its source phases are not all complete. "
            "Pass early=True to open it with the qualifiers known so far."
        )

    qualified = resolve(t, phase, seed_ties=policy is TiePolicy.SEED)
    entrants, avoid = qualified.entrants, _rematches(phase, qualified)
    if new_seed_order is not None:
        entrants, avoid = _named_entrants(t, new_seed_order), None
    elif early:
        _require_fillable(phase)
    elif qualified.ties and policy is TiePolicy.REFUSE:
        raise CutoffTieError(_tie_message(phase_id, qualified), qualified.ties)

    pure = [p.id for p in entrants]
    entrants = _apart(entrants, phase, avoid)
    if new_seed_order is None and _parts_swiss(phase, qualified) and not qualified.waiting:
        entrants = _swiss_apart(entrants, phase, qualified)
    waiting = set(qualified.waiting) if new_seed_order is None else set()
    rosters = _rosters(t, phase, entrants)
    brackets = _build_brackets(
        entrants, phase, BracketState.DRAFT, avoid_rematches=avoid,
        rosters=rosters, audit=audit,
    )
    if (last := _first_half(t, phase)) is not None:
        reverse_fixtures(brackets[0], last)
    for b in brackets:
        if here := [p.id for p in b.participants if p.id in waiting]:
            b.config["awaiting"] = here
            settle_initial(b)

    def apply(p: Phase) -> None:
        p.brackets = brackets
        p.state = BracketState.DRAFT

    new = _with_phase(t, phase_id, apply)
    data: dict[str, Any] = {
        "seed_order": [p.id for p in entrants], "manual": new_seed_order is not None,
    }
    if moved := [pid for pid, p in zip(pure, entrants, strict=True) if pid != p.id]:
        data["kept_apart"] = [[pid, pure.index(pid) + 1] for pid in moved]  # and their own seed
    if waiting:
        data["awaiting"] = len(waiting)
    if qualified.ties and new_seed_order is None and policy is TiePolicy.SEED:
        data["ties_by_seed"] = [list(tie.participant_ids) for tie in qualified.ties]
    record(new, "draft_phase", target=phase_id, data=data, audit=audit)
    return new


def fill_phase(
    t: Tournament,
    phase_id: str,
    *,
    ties: TiePolicy | str = TiePolicy.REFUSE,
    audit: Audit | None = None,
) -> Tournament:
    """Seat whoever has qualified since a phase was opened with ``draft_phase(..., early=True)``.

    Call it after a pool finishes, or after any result: with nobody new to seat it returns ``t``
    itself. The layout never moves, and matches already played stay. Players level across the cut
    keep waiting, and ``cutoff_ties`` lists them, unless ``ties="seed"``. Places compared
    across pools ("best third") wait for the last pool, and are then shared out among the seats
    kept for them so that pool-mates stay apart.

    If a pool ends with fewer finishers than places because players withdrew, one of those players
    takes the empty seat, so the opponent there gets a forfeit win.
    """
    guard_tournament_ended(t)
    policy = TiePolicy.coerce(ties)
    phase = find_phase(t, phase_id)
    waiting = awaiting_ids(phase)
    if not waiting:
        return t
    holding = {p.id for b in phase.brackets for p in b.participants}
    qualified = resolve(t, phase, seed_ties=policy is TiePolicy.SEED, seated=holding)
    arrived = {s.uid: p for s, p in qualified.who.items() if s.uid in waiting}
    if not arrived:
        return t
    if repeated := [p.id for p in arrived.values() if p.id in holding]:
        raise BracketStateError(
            f"{repeated!r} qualified for phase {phase_id!r} twice: its entrants overlap. "
            "revert_phase it, then draft it once every pool is done."
        )
    if _parts_swiss(phase, qualified):
        by_id = {p.id: p for p in arrived.values()}
        here = {s.uid: arrived[s.uid].id for s in qualified.seats if s.uid in arrived}
        sits = seat_by_record(phase.brackets[0], here, qualified.met, qualified.record_of)
        arrived = {uid: by_id[pid] for uid, pid in sits.items()}
    else:
        arrived = _across_apart(phase, qualified, arrived)
    new = copy.deepcopy(t)
    for b in find_phase(new, phase_id).brackets:
        fill_seats(b, {uid: p for uid, p in arrived.items() if uid in b.config.get("awaiting", ())},
                   audit=audit)
    record(new, "fill_phase", target=phase_id,
           data={"seated": [[uid, p.id] for uid, p in arrived.items()]}, audit=audit)
    return new


def _undecided_phase(t: Tournament, phase_id: str, verb: str) -> Phase:
    """The named phase, if building it from scratch would lose nothing."""
    phase = find_phase(t, phase_id)
    if phase.entrants is None:
        raise ValidationError(f"Phase {phase_id!r} is the field phase; it is not {verb}.")
    if phase.brackets and phase.state is not BracketState.DRAFT:
        raise BracketStateError(
            f"Phase {phase_id!r} is already published. revert_phase it first, which discards "
            "its results."
        )
    return phase


def _rematches(phase: Phase, qualified: Field) -> Field | None:
    """What rematch avoidance needs, where the phase uses it."""
    assert phase.entrants is not None
    pools = {qualified.pool_of[p.id] for p in qualified.entrants}
    return qualified if phase.entrants.seeding == "snake" and len(pools) > 1 else None


def _apart(entrants: list[Participant], phase: Phase, avoid: Field | None) -> list[Participant]:
    """The seed order for an elimination phase, with pool-mates kept as far apart as is fair."""
    if avoid is None or not seats_one_bracket(phase) or len(entrants) < 2:
        return entrants
    by_id = {p.id: p for p in entrants}
    pure = build(phase.format, _reseed(entrants), phase.config, state=BracketState.DRAFT)
    return [by_id[pid] for pid in keep_apart(pure, avoid.pool_of, avoid.rank_of)]


def _parts_swiss(phase: Phase, qualified: Field) -> bool:
    """Whether to keep apart players who have met in the Swiss table they all came from."""
    assert phase.entrants is not None
    return bool(qualified.met) and phase.entrants.seeding == "snake" and seats_one_bracket(phase)


def _swiss_apart(
    entrants: list[Participant], phase: Phase, qualified: Field
) -> list[Participant]:
    """The seed order after a Swiss phase, with rematches put off by trades within a record."""
    if len(entrants) < 2:
        return entrants
    by_id = {p.id: p for p in entrants}
    pure = build(phase.format, _reseed(entrants), phase.config, state=BracketState.DRAFT)
    sits = seat_by_record(pure, {pid: pid for pid in by_id}, qualified.met, qualified.record_of)
    return [by_id[sits[pid]] for pid in by_id]


def _across_apart(
    phase: Phase, qualified: Field, arrived: dict[int, Participant]
) -> dict[int, Participant]:
    """Share out the seats decided across pools, like a best third, now that their pools are known.

    They were laid out blind. They are all still empty, so nobody already seated is moved.
    """
    assert phase.entrants is not None
    across = [
        s.uid for s in qualified.seats
        if s.group is None and s.uid in arrived and arrived[s.uid].id in qualified.rank_of
    ]
    if phase.entrants.seeding != "snake" or not seats_one_bracket(phase) or len(across) < 2:
        return arrived
    by_id = {arrived[uid].id: arrived[uid] for uid in across}
    waiting = {uid: arrived[uid].id for uid in across}
    # The last pool's own players take their seats at the same moment.
    pool_of = qualified.pool_of | {
        uid: qualified.pool_of[p.id] for uid, p in arrived.items() if p.id in qualified.pool_of
    }
    for uid in across:
        del pool_of[uid]
    sits = seat_apart(phase.brackets[0], waiting, pool_of, qualified.rank_of)
    return arrived | {uid: by_id[pid] for uid, pid in sits.items()}


def _require_fillable(phase: Phase) -> None:
    """Refuse to open a phase early when its seats could never be filled one by one."""
    assert phase.entrants is not None
    if phase.format == "gauntlet" and phase.config.get("opponent_choice"):
        raise ValidationError(
            f"Phase {phase.id!r} lets players choose opponents, so it can't open before "
            "everyone in it is known."
        )
    if phase.group_assignment != "snake" or phase.entrants.spares:
        why = "has spares" if phase.entrants.spares else "keeps its players in set groups"
        raise ValidationError(
            f"Phase {phase.id!r} {why}, so it can't open before everyone in it is known."
        )
    refs = phase.entrants.sources
    for i, a in enumerate(refs):
        if clash := next((b for b in refs[:i] if _may_overlap(a, b)), None):
            raise ValidationError(
                f"Phase {phase.id!r} can take the same player from {clash.phase!r} two ways, so "
                "it can't open before everyone in it is known."
            )


def _may_overlap(a: SlotRef, b: SlotRef) -> bool:
    """Whether two references of different kinds could turn out to be the same player."""
    if a.phase != b.phase:  # a combined table has the players of each phase in it
        return bool(set(split_table(a.phase)) & set(split_table(b.phase)))
    if None not in (a.conference, b.conference) and (
        a.conference != b.conference
    ):
        return False
    if a.group is not None and b.group is not None:
        return False
    if a.nth is not None and b.nth is not None:
        return a.place == b.place and a.conference != b.conference
    of_place = [r for r in (a, b) if r.group is not None or r.nth is not None]
    if len(of_place) == 2:
        return a.place == b.place or ALL_PLACES in (a.place, b.place)
    if len(of_place) == 1:  # against places in a table, which may leave out the top few
        [placed], [table] = of_place, [r for r in (a, b) if r is not of_place[0]]
        return placed.place == ALL_PLACES or placed.place > table.after
    return (a.conference, a.after) != (b.conference, b.after)


def _tie_message(phase_id: str, qualified: Field) -> str:
    said = [
        f"{list(tie.participant_ids)!r} are level for {tie.seats} "
        f"{'place' if tie.seats == 1 else 'places'} from {tie.phase!r}"
        + (f" group {tie.group}" if tie.group is not None else "")
        + (f" conference {tie.conference}" if tie.conference is not None else "")
        for tie in qualified.ties
    ]
    return (
        f"Phase {phase_id!r} can't be drafted yet: {'; '.join(said)}. Settle it with break_tie() "
        'or play_tiebreak(), or pass ties="seed" to let the better seeds through.'
    )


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
    phase = _undecided_phase(t, phase_id, "previewed")
    blank = resolve(t, phase, blank=True)
    avoid = _rematches(phase, blank)
    brackets = _build_brackets(
        _apart(blank.entrants, phase, avoid), phase, BracketState.DRAFT, avoid_rematches=avoid,
        audit=audit,
    )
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
    ties: TiePolicy | str = TiePolicy.REFUSE,
    early: bool = False,
    audit: Audit | None = None,
) -> Tournament:
    """Convenience: draft a phase from upstream results and publish it in one step.

    ``ties`` and ``early`` are as for :func:`draft_phase`.

    Records both acts, not one ``advance_phase`` act: this really is a draft and then a publish,
    and both are public operations the caller could have made separately. Collapsing them to one
    event would make two tournaments with identical boards compare unequal purely because of which
    convenience function built them.
    """
    drafted = draft_phase(t, phase_id, new_seed_order, ties=ties, early=early, audit=audit)
    return publish_phase(drafted, phase_id, audit=audit)
