"""One final placement for a whole multi-stage event.

Each phase only ranks its own entrants: a playoff bracket of eight says nothing about the
sixteen who went out in pools. ``tournament_placements`` puts every entrant in one list, the way
an event's results page does: whoever reached a later phase finishes above everyone who went out
before it, and within a phase the phase's own ranking decides.
"""

from __future__ import annotations

from typing import Any

from ..advancement.placement import get_placements
from ..errors import BracketStateError, ValidationError
from ..models.bracket import Bracket
from ..models.enums import STANDINGS_FORMATS, BracketState
from ..models.placement import Placement
from ..models.tournament import Phase, Tournament
from ..naming.round_names import ordinal
from ..tiebreakers.standings import get_standings
from .qualifying import awaiting_ids
from .wiring import all_brackets_complete, divisioned_league, table_phases

__all__ = ["tournament_placements"]



def tournament_placements(
    t: Tournament, phase_order: list[str] | None = None
) -> list[Placement]:
    """Every entrant's final position in the whole event, once every phase is complete.

    Phases are ranked deepest first: a phase fed by another finishes above it, so the playoff
    bracket's eight come first, then the pool finishers who did not qualify. Within a phase,
    finishers are grouped by their place in their own group, so with four pools the four
    third-placed players share a tier ("Top 12" after an eight-player playoff). A tier's members
    get consecutive positions in seed order and share a "Top N" label, as ``get_placements``
    labels a bracket's ties. Two phases at the same depth (a gold and a silver bracket both
    drawn from pools) rank in the order they were declared; pass ``phase_order`` (phase ids,
    best first) to say otherwise.

    ``eliminated_in`` names the phase, and the round where the phase's own placement knows it
    (``"playoffs: Quarterfinals"``). Participants no phase ranks (struck from a league by an
    ``EXPUNGE``) are left out. After :func:`~pybracket.end_tournament`, phases that never started
    are skipped, so the ones before them decide.
    """
    phases = _ordered(t, phase_order)
    if "ended" in t.config:  # phases that never started have nothing to rank
        phases = [p for p in phases if p.brackets and p.state is not BracketState.DRAFT]
    unfinished = [p.id for p in phases if not all_brackets_complete(p)]
    if unfinished:
        raise BracketStateError(
            f"Phases {unfinished} are not complete; the event has no final placement yet."
        )
    seed_of = {p.id: p.seed for p in t.participants}
    placed: set[Any] = set()
    nobody = {uid for phase in phases for uid in awaiting_ids(phase)}  # seats never filled
    out: list[Placement] = []
    final_phase = True
    for phase in phases:
        for tier in _tiers(phase):
            fresh = sorted(
                (entry for entry in tier if entry[0] not in placed and entry[0] not in nobody),
                key=lambda entry: seed_of.get(entry[0], 0),
            )
            if not fresh:
                continue
            first = len(out) + 1
            label = ordinal(first) if len(fresh) == 1 else f"Top {first + len(fresh) - 1}"
            for pid, where in fresh:
                champion = final_phase and first == 1 and len(fresh) == 1
                out.append(
                    Placement(
                        participant_id=pid,
                        position=len(out) + 1,
                        position_label=label,
                        eliminated_in="" if champion else _where(phase, where),
                    )
                )
                placed.add(pid)
        final_phase = False
    return out


def _ordered(t: Tournament, phase_order: list[str] | None) -> list[Phase]:
    by_id = {p.id: p for p in t.phases}
    if phase_order is not None:
        if sorted(phase_order) != sorted(by_id):
            raise ValidationError(
                f"phase_order must list every phase once: {sorted(by_id)}."
            )
        return [by_id[pid] for pid in phase_order]
    depth: dict[str, int] = {}
    for phase in t.phases:  # a phase only references earlier ones
        sources = phase.entrants.refs if phase.entrants is not None else []
        depth[phase.id] = 1 + max((depth[p.id] for s in sources for p in table_phases(t, s.phase)), default=-1)
    index = {p.id: i for i, p in enumerate(t.phases)}
    return sorted(t.phases, key=lambda p: (-depth[p.id], index[p.id]))


def _tiers(phase: Phase) -> list[list[tuple[Any, str]]]:
    """The phase's finishers, best tier first; each tier a list of ``(id, round name)``."""
    league = divisioned_league(phase)
    ranked: list[dict[int, list[tuple[Any, str]]]] = []
    if league is not None:
        from ..formats.league import division_standings, league_levels

        for d, level in enumerate(league_levels(league)):
            # In a tiered league, the last of one tier finishes above the first of the next.
            above = level * len(league.participants)
            ranked.append(_by_rank([(s.participant_id, above + s.rank, "") for s in
                                    division_standings(league, d)]))
    else:
        ranked = [_by_rank(_ranks(b)) for b in phase.brackets]
    ranks = sorted({r for group in ranked for r in group})
    return [[entry for group in ranked for entry in group.get(r, [])] for r in ranks]


def _ranks(bracket: Bracket) -> list[tuple[Any, int, str]]:
    """``(id, rank, round name)``, where tied finishers share the rank of the first of them."""
    if bracket.format in STANDINGS_FORMATS:
        return [(s.participant_id, s.rank, "") for s in get_standings(bracket)]
    out: list[tuple[Any, int, str]] = []
    first_of: dict[str, int] = {}
    for pl in sorted(get_placements(bracket), key=lambda pl: pl.position):
        rank = first_of.setdefault(pl.position_label, pl.position)
        out.append((pl.participant_id, rank, pl.eliminated_in))
    return out


def _by_rank(rows: list[tuple[Any, int, str]]) -> dict[int, list[tuple[Any, str]]]:
    grouped: dict[int, list[tuple[Any, str]]] = {}
    for pid, rank, where in rows:
        grouped.setdefault(rank, []).append((pid, where))
    return grouped


def _where(phase: Phase, round_name: str) -> str:
    return f"{phase.id}: {round_name}" if round_name else phase.id
