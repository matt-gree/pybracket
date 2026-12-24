"""Multi-stage tournaments: chain phases of any format under one umbrella.

A :class:`~pybracket.Tournament` is an ordered list of :class:`~pybracket.Phase` objects. The first
is seeded from the participant field; every later one draws its entrants from earlier phases through
a :class:`~pybracket.Qualification` of :class:`~pybracket.SlotRef` references. See
MULTISTAGE_DESIGN.md.

- ``wiring``: naming finishing places.
- ``qualifying``: who has earned each place so far.
- ``phases``: building phases, and draft -> publish.
- ``ties``: settling who goes through when players finish level.
- ``entries``: late arrivals.
- ``corrections``: edits and withdrawals once later phases may depend on the result.
- ``placements``: one final standing for the whole event.
"""

from __future__ import annotations

from .corrections import (
    dependent_phases,
    edit_changes_advancement,
    edit_phase_result,
    unwind_phase_result,
    withdraw_participant,
    withdrawal_changes_advancement,
)
from .ending import end_phase, end_tournament, resume_phase, resume_tournament
from .entries import enter_participant
from .phases import (
    advance_phase,
    draft_phase,
    fill_phase,
    generate_tournament,
    preview_phase,
    publish_phase,
    revert_phase,
)
from .placements import tournament_placements
from .qualifying import phase_results, phase_standings
from .ties import adjust_phase_points, break_tie, cutoff_ties, set_phase_tiebreakers
from .wiring import (
    all_of,
    best_of_place,
    is_phase_draftable,
    phase_is_complete,
    place,
    places,
    reseeded,
    top,
    top_of_each_group,
    wild_cards,
)

__all__ = [
    "generate_tournament",
    "draft_phase",
    "fill_phase",
    "cutoff_ties",
    "break_tie",
    "set_phase_tiebreakers",
    "adjust_phase_points",
    "enter_participant",
    "preview_phase",
    "publish_phase",
    "revert_phase",
    "advance_phase",
    "phase_results",
    "phase_standings",
    "phase_is_complete",
    "is_phase_draftable",
    "end_phase",
    "resume_phase",
    "end_tournament",
    "resume_tournament",
    "tournament_placements",
    "dependent_phases",
    "edit_changes_advancement",
    "edit_phase_result",
    "unwind_phase_result",
    "withdraw_participant",
    "withdrawal_changes_advancement",
    "all_of",
    "top",
    "top_of_each_group",
    "wild_cards",
    "reseeded",
    "places",
    "place",
    "best_of_place",
]
