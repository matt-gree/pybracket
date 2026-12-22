"""Naming finishing places, and looking phases up. ``qualifying`` turns places into entrants."""

from __future__ import annotations

from ..advancement.queries import is_complete
from ..errors import BracketStateError, ValidationError
from ..models.bracket import Bracket
from ..models.tournament import ALL_PLACES, EACH_GROUP, Phase, SlotRef, Tournament

__all__ = [
    "all_of",
    "top",
    "top_of_each_group",
    "places",
    "place",
    "best_of_place",
    "phase_is_complete",
    "is_phase_draftable",
    "find_phase",
    "all_brackets_complete",
    "divisioned_league",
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


def best_of_place(phase: str, p: int, n: int) -> list[SlotRef]:
    """The best ``n`` of everyone who finished ``p``-th in their group, on record per match.

    ``top_of_each_group("pools", 2) + best_of_place("pools", 3, 2)`` is every pool's top two and
    the two best thirds.
    """
    return [SlotRef(phase, p, nth=k) for k in range(1, n + 1)]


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
