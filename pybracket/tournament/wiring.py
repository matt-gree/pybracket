"""Naming finishing places, and looking phases up. ``qualifying`` turns places into entrants."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..advancement.queries import is_complete
from ..errors import BracketStateError, ValidationError
from ..models.bracket import Bracket
from ..models.enums import OPEN_STATUSES, SettlePolicy
from ..models.match import Match
from ..models.points import PointsSystem
from ..models.tournament import (
    ALL_PLACES,
    EACH_GROUP,
    Phase,
    PhaseSpec,
    Qualification,
    SlotRef,
    Tournament,
)
from ..utils.math import next_power_of_2

__all__ = [
    "all_of",
    "top",
    "top_of_each_group",
    "places",
    "place",
    "best_of_place",
    "wild_cards",
    "reseeded",
    "phase_is_complete",
    "is_phase_draftable",
    "find_phase",
    "all_brackets_complete",
    "divisioned_league",
]


# --------------------------------------------------------------------------------------
# SlotRef convenience constructors. A spec string is "phase" or "phase#group", and the phase can be
# "spring+fall": one table over the matches of both.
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


def top(spec: str, n: int, *, conference: int | None = None) -> list[SlotRef]:
    """The top ``n`` finishers of a phase, a specific group (``"phase#g"``) or a conference."""
    phase, group = _split(spec)
    return [SlotRef(phase, k, group, conference=conference) for k in range(1, n + 1)]


def top_of_each_group(phase: str, n: int) -> list[SlotRef]:
    """The top ``n`` of *every* group in a phase (sugar for grouped phases)."""
    return [SlotRef(phase, k, EACH_GROUP) for k in range(1, n + 1)]


def places(spec: str, lo: int, hi: int) -> list[SlotRef]:
    """Finishing places ``lo..hi`` (inclusive) of a phase or group."""
    phase, group = _split(spec)
    return [SlotRef(phase, k, group) for k in range(lo, hi + 1)]


def best_of_place(
    phase: str, p: int, n: int, *, conference: int | None = None
) -> list[SlotRef]:
    """The best ``n`` of everyone who finished ``p``-th in their group, on record per match.

    ``top_of_each_group("pools", 2) + best_of_place("pools", 3, 2)`` is every pool's top two and
    the two best thirds. With ``conference``, only that conference's divisions are compared.
    """
    return [SlotRef(phase, p, nth=k, conference=conference) for k in range(1, n + 1)]


def wild_cards(
    phase: str, n: int, *, after: int = 1, conference: int | None = None
) -> list[SlotRef]:
    """The next best ``n`` once the top ``after`` of every group are in, whatever their place.

    A division's second and third can both get one. In a league they are ranked on the league's
    own table, or the ``conference``'s. Four division winners and three wild cards, in that order::

        best_of_place("season", 1, 4, conference=0) + wild_cards("season", 3, conference=0)
    """
    return [SlotRef(phase, k, conference=conference, after=after) for k in range(1, n + 1)]


def reseeded(
    name: str,
    sources: list[SlotRef],
    teams: int,
    *,
    seeding: str = "snake",
    config: dict[str, Any] | None = None,
) -> list[PhaseSpec]:
    """A playoff whose best team left always plays the worst one left, as a phase per round.

    Each round is a single elimination that stops after one round and feeds everyone still in to
    the next, in the order they were first seeded. ``teams`` is how many places ``sources`` names,
    and the top seeds rest in the first round if it isn't a power of two. The NFL's, for one
    conference of a season::

        seven = best_of_place("season", 1, 4, conference=0) + wild_cards("season", 3, conference=0)
        phases = [season, *reseeded("afc", seven, teams=7)]

    The phases are ``"afc round 1"``, ``"afc round 2"`` and ``"afc"``, the final, so ``place("afc",
    1)`` is the winner. ``advance_phase`` opens each when the one before is done. ``seeding`` is
    how ``sources`` are seeded, as in :class:`~pybracket.Qualification`, and ``config`` has any
    single elimination options for the final.
    """
    if teams < 3:
        raise ValidationError(f"Reseeding needs at least 3 teams, got {teams}.")
    out: list[PhaseSpec] = []
    entrants = Qualification(list(sources), seeding=seeding)
    left = next_power_of_2(teams) // 2
    while left >= 2:
        phase = f"{name} round {len(out) + 1}"
        out.append(PhaseSpec(phase, "single_elim", entrants=entrants, config={"survivors": left}))
        entrants = Qualification(top(phase, left), seeding="rank")
        left //= 2
    return [*out, PhaseSpec(name, "single_elim", entrants=entrants, config=dict(config or {}))]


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


def table_phases(t: Tournament, name: str) -> list[Phase]:
    """The phases whose results a source counts: one, or several for ``"spring+fall"``."""
    if "+" not in name or any(p.id == name for p in t.phases):
        return [find_phase(t, name)]
    return sorted((find_phase(t, part) for part in split_table(name)), key=t.phases.index)


def split_table(name: str) -> list[str]:
    return [part.strip() for part in name.split("+")]


def check_table(name: str, phases: list[Phase]) -> None:
    for p in phases:
        if p.format not in ("league", "round_robin") or (p.format != "league" and p.groups > 1):
            raise ValidationError(
                f"{name!r} adds up tables, so each phase must be a league or one round robin; "
                f"{p.id!r} isn't."
            )


def table_phase(t: Tournament, name: str) -> Phase:
    """The phase a source reads. ``"spring+fall"`` is one table over both phases' matches.

    It is read-only: a stand-in for the last of them, for ranking its players on everything they
    played. Its rules, divisions and tiebreakers are the last phase's.
    """
    phases = table_phases(t, name)
    last = phases[-1]
    if len(phases) == 1:
        return last
    check_table(name, phases)
    if not all(p.brackets for p in phases):
        return replace(last, id=name, brackets=[])
    boards = [p.brackets[0] for p in phases]
    systems = [PointsSystem.coerce(b.config.get("points_system")) for b in boards]
    if any(s != systems[-1] for s in systems):
        raise ValidationError(f"{name!r} can't be one table: its phases give different points.")
    config = {k: v for k, v in boards[-1].config.items() if k not in ("ended", "adjustments")}
    matches: list[Match] = []
    adjusted: dict[Any, tuple[float, list[str]]] = {}
    for b in boards:
        ended = b.config.get("ended")
        if b.config.get("rank_by") == "average" or (
            ended and SettlePolicy(ended.get("settle", SettlePolicy.TOTAL)) is not SettlePolicy.TOTAL
        ):
            config["rank_by"] = "average"
        # Tiebreak matches settled that table alone, and an ended one's unplayed matches are over.
        matches += [
            m for m in b.matches
            if m.tiebreak_set is None and (not ended or m.status not in OPEN_STATUSES)
        ]
        for pid, amount, reason in b.config.get("adjustments", ()):
            total, reasons = adjusted.get(pid, (0.0, []))
            adjusted[pid] = (total + amount, reasons + ([reason] if reason else []))
    if adjusted:
        config["adjustments"] = [
            [pid, total, "; ".join(reasons) or None] for pid, (total, reasons) in adjusted.items()
        ]
    return replace(last, id=name, brackets=[replace(boards[-1], matches=matches, config=config)])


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
    return all(all_brackets_complete(table_phase(t, ref.phase)) for ref in phase.entrants.refs)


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
