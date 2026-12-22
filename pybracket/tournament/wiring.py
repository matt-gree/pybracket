"""Who qualifies from where: naming finishing places, ranking a finished phase, seeding the next."""

from __future__ import annotations

from typing import Any

from ..advancement.placement import get_placements
from ..advancement.queries import is_complete
from ..errors import BracketStateError, ValidationError
from ..formats.league import division_standings
from ..models.bracket import Bracket
from ..models.enums import STANDINGS_FORMATS
from ..models.participant import Participant
from ..models.tournament import (
    ALL_PLACES,
    EACH_GROUP,
    Phase,
    Qualification,
    Ranked,
    SlotRef,
    Tournament,
)
from ..seeding.pool_seeding import qualifier_seed_order
from ..tiebreakers.standings import get_standings

__all__ = [
    "all_of",
    "top",
    "top_of_each_group",
    "places",
    "place",
    "phase_is_complete",
    "is_phase_draftable",
    "phase_results",
    "find_phase",
    "all_brackets_complete",
    "divisioned_league",
    "resolve_entrants",
]


# --------------------------------------------------------------------------------------
# SlotRef convenience constructors. A spec string is "phase" or "phase#group".
# --------------------------------------------------------------------------------------


def _split(spec: str) -> tuple[str, int | None]:
    if "#" in spec:
        phase, group = spec.split("#", 1)
        return phase, int(group)
    return spec, None


def all_of(spec: str) -> list[SlotRef]:
    """Every finisher of a phase (``"phase"``) or a specific group (``"phase#g"``)."""
    phase, group = _split(spec)
    return [SlotRef(phase, ALL_PLACES, group)]


def top(spec: str, n: int) -> list[SlotRef]:
    """The top ``n`` finishers of a phase or a specific group (``"phase#g"``)."""
    phase, group = _split(spec)
    return [SlotRef(phase, k, group) for k in range(1, n + 1)]


def top_of_each_group(phase: str, n: int) -> list[SlotRef]:
    """The top ``n`` of *every* group in a phase (sugar for grouped phases)."""
    return [SlotRef(phase, k, EACH_GROUP) for k in range(1, n + 1)]


def places(spec: str, lo: int, hi: int) -> list[SlotRef]:
    """Finishing places ``lo..hi`` (inclusive) of a phase or group."""
    phase, group = _split(spec)
    return [SlotRef(phase, k, group) for k in range(lo, hi + 1)]


def place(spec: str, p: int) -> SlotRef:
    """A single finishing place ``p`` of a phase or group."""
    phase, group = _split(spec)
    return SlotRef(phase, p, group)


# --------------------------------------------------------------------------------------
# Lookups and readiness
# --------------------------------------------------------------------------------------


def find_phase(t: Tournament, phase_id: str) -> Phase:
    for p in t.phases:
        if p.id == phase_id:
            return p
    known = ", ".join(repr(p.id) for p in t.phases)
    raise ValidationError(f"No phase with id {phase_id!r}: this tournament has {known}.")


def guard_tournament_ended(t: Tournament) -> None:
    if "ended" in t.config:
        raise BracketStateError(
            "This tournament was ended early. Call resume_tournament() first."
        )


def all_brackets_complete(phase: Phase) -> bool:
    return bool(phase.brackets) and all(is_complete(b) for b in phase.brackets)


def phase_is_complete(t: Tournament, phase_id: str) -> bool:
    """True once every sub-bracket of the phase is complete (unlocks its dependents)."""
    return all_brackets_complete(find_phase(t, phase_id))


def is_phase_draftable(t: Tournament, phase_id: str) -> bool:
    """A phase is draftable iff every phase named by its entrants is complete."""
    phase = find_phase(t, phase_id)
    if phase.entrants is None:
        return False  # phase 0 is built at generation time, never drafted
    return all(all_brackets_complete(find_phase(t, ref.phase)) for ref in phase.entrants.sources)


# --------------------------------------------------------------------------------------
# Phase results (what a SlotRef resolves against)
# --------------------------------------------------------------------------------------


def _group_results(bracket: Bracket, group_index: int) -> list[Ranked]:
    if bracket.format in STANDINGS_FORMATS:
        return [
            Ranked(s.participant_id, s.rank, group_index) for s in get_standings(bracket)
        ]
    placements = sorted(get_placements(bracket), key=lambda pl: pl.position)
    return [Ranked(pl.participant_id, pl.position, group_index) for pl in placements]


def divisioned_league(phase: Phase) -> Bracket | None:
    """The phase's single bracket if it is a league split into >1 division, else None.

    A divisioned league keeps every team in one bracket (so cross-division games can exist), so
    its "groups" are division labels inside that bracket rather than separate sub-brackets.
    """
    if len(phase.brackets) == 1 and phase.brackets[0].format == "league":
        bracket = phase.brackets[0]
        if len(bracket.config.get("divisions") or []) > 1:
            return bracket
    return None


def _phase_group_count(phase: Phase) -> int:
    league = divisioned_league(phase)
    if league is not None:
        return len(league.config["divisions"])
    return len(phase.brackets) if phase.brackets else phase.groups


def _group_size(phase: Phase, group: int) -> int:
    league = divisioned_league(phase)
    if league is not None:
        return len(league.config["divisions"][group])
    return len(phase.brackets[group].participants)


def _league_division_results(bracket: Bracket, division: int) -> list[Ranked]:
    return [
        Ranked(s.participant_id, s.rank, division)
        for s in division_standings(bracket, division)
    ]


def phase_results(t: Tournament, phase_id: str, group: int | None = None) -> list[Ranked]:
    """Ranked finishers of a phase, overall (``group=None``) or for one group.

    Standings-based formats (round-robin, Swiss) rank by ``get_standings``; elimination
    formats by ``get_placements``. Only meaningful once the relevant bracket(s) are complete.
    """
    phase = find_phase(t, phase_id)
    if group is not None:
        league = divisioned_league(phase)
        if league is not None:
            return _league_division_results(league, group)
        return _group_results(phase.brackets[group], group)
    if len(phase.brackets) == 1:
        return _group_results(phase.brackets[0], 0)
    out: list[Ranked] = []
    for i, bracket in enumerate(phase.brackets):
        out.extend(_group_results(bracket, i))
    return out


# --------------------------------------------------------------------------------------
# Source resolution -> a seed order for the downstream phase
# --------------------------------------------------------------------------------------


def _placeholder(phase_id: str, group: int, place_: int, uid: int) -> Participant:
    """A stand-in finisher for previews, naming the upstream position it represents."""
    return Participant(
        id=uid,
        seed=place_,
        name=f"{phase_id} G{group}#{place_}",
        stats={"origin_phase": phase_id, "origin_group": group, "origin_place": place_,
               "placeholder": True},
    )


def _source_finishers(
    t: Tournament, phase_id: str, group: int | None, *, preview: bool, uid_base: int
) -> list[Participant]:
    """Rank-ordered finishers of a phase/group: real participants, or placeholders for a
    preview / a source that has not finished yet."""
    phase = find_phase(t, phase_id)
    real = not preview and all_brackets_complete(phase)
    if real:
        by_id = {p.id: p for p in t.participants}
        # Skip-and-promote: a participant who withdrew during the season does not qualify out of
        # it, and the next finisher moves up — because ``_resolve`` selects by index into this
        # list, so dropping 2nd place makes ``place=2`` resolve to whoever finished 3rd. Without
        # this a team that folded in March still gets built into the playoff bracket in May.
        return [
            by_id[r.participant_id]
            for r in phase_results(t, phase_id, group)
            if not by_id[r.participant_id].withdrawn
        ]

    # Placeholder path: size each group from its built bracket.
    if not phase.brackets:
        raise BracketStateError(
            f"Cannot preview against phase {phase_id!r}: its brackets are not built yet."
        )
    g = 0 if group is None else group
    size = _group_size(phase, g)
    return [_placeholder(phase_id, g, k, uid_base - k) for k in range(1, size + 1)]


def _expand_groups(ref: SlotRef, phase: Phase) -> list[int | None]:
    if ref.group == EACH_GROUP:
        return list(range(_phase_group_count(phase)))
    return [ref.group]


def resolve_entrants(
    t: Tournament, qual: Qualification, *, preview: bool
) -> tuple[list[Participant], list[list[Participant]]]:
    """Resolve a Qualification into (seed_order, ranked_by_source).

    ``ranked_by_source`` is one rank-ordered list per distinct origin (phase, group), in
    source order — the input to the merge seeder and the rematch-avoidance repair.
    """
    order_keys: list[tuple[str, int | None]] = []
    chosen: dict[tuple[str, int | None], tuple[list[Participant], set[Any]]] = {}
    given_order: list[Participant] = []

    for src_idx, ref in enumerate(qual.sources):
        phase = find_phase(t, ref.phase)
        for group in _expand_groups(ref, phase):
            key = (ref.phase, group)
            if key not in chosen:
                # Materialize a source's finishers exactly once, so every ref that selects
                # from it (e.g. top_of_each_group emits one ref per place) shares the same
                # objects and placeholder ids.
                uid_base = -((src_idx + 1) * 1_000_000 + ((group or 0) + 1) * 1000)
                chosen[key] = (
                    _source_finishers(t, ref.phase, group, preview=preview, uid_base=uid_base),
                    set(),
                )
                order_keys.append(key)
            finishers, ids = chosen[key]

            if ref.place == ALL_PLACES:
                selected = finishers
            elif ref.place - 1 < len(finishers):
                selected = [finishers[ref.place - 1]]
            else:
                raise ValidationError(
                    f"SlotRef place {ref.place} exceeds size {len(finishers)} of "
                    f"{ref.phase!r} group {group}."
                )
            for p in selected:
                ids.add(p.id)
                given_order.append(p)

    ranked_by_source: list[list[Participant]] = []
    for key in order_keys:
        finishers, ids = chosen[key]
        ranked_by_source.append([p for p in finishers if p.id in ids])

    seeding = qual.seeding
    if seeding == "manual":
        seen: set[Any] = set()
        seed_order: list[Participant] = []
        for p in given_order:
            if p.id not in seen:
                seen.add(p.id)
                seed_order.append(p)
    else:
        max_len = max((len(s) for s in ranked_by_source), default=0)
        seed_order = qualifier_seed_order(
            ranked_by_source, max_len, snake_shuffle=(seeding == "snake")
        )
    return seed_order, ranked_by_source
