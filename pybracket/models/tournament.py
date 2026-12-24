from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .audit import Event
from .bracket import Bracket
from .enums import BracketState
from .participant import Participant

__all__ = [
    "ALL_PLACES",
    "EACH_GROUP",
    "SlotRef",
    "CutoffTie",
    "Qualification",
    "Phase",
    "Tournament",
    "PhaseSpec",
    "Ranked",
]

# Sentinels used inside a SlotRef so the boundary wiring can be written before the upstream
# phase's exact size / group count is known. Both expand at resolution time (see tournament.py).
ALL_PLACES = 0  # place == 0  -> every finisher of the referenced group, in rank order
EACH_GROUP = -1  # group == -1 -> replicate this ref once per group of the source phase


@dataclass(frozen=True)
class SlotRef:
    """A reference to a ranked finishing position of an upstream phase.

    ``place`` is 1-based, or :data:`ALL_PLACES` to mean "every finisher". ``group`` is the
    0-based group index within the source phase, ``None`` for the phase's overall ranking, or
    :data:`EACH_GROUP` to mean "one ref per group". Resolves to a concrete participant only once
    the source phase is complete; before that it renders as a named placeholder for previews.

    A phase's overall ranking compares its groups place by place: every group winner, then every
    runner-up, each on their record per match. ``nth`` picks from one place across the groups:
    ``SlotRef("pools", 3, nth=1)`` is the best third-placed player.
    """

    phase: str
    place: int = ALL_PLACES
    group: int | None = None
    nth: int | None = None


@dataclass(frozen=True)
class CutoffTie:
    """Finishers nothing could separate, when only some of them go through.

    ``seats`` of the ``participant_ids`` advance. They are level from ``place`` down in ``group``
    or, where ``group`` is ``None``, level with the others who finished ``place``-th in their own.
    """

    phase: str
    group: int | None
    place: int
    participant_ids: tuple[Any, ...]
    seats: int


@dataclass
class Qualification:
    """How a phase's entrants are drawn from, and seeded out of, upstream phases."""

    sources: list[SlotRef]
    seeding: str = "snake"  # 'snake' | 'rank' | 'manual' (library recommends; TO overrides)


@dataclass
class Phase:
    id: str
    format: str
    config: dict[str, Any] = field(default_factory=dict)
    entrants: Qualification | None = None  # None = phase 0, seeded from the tournament field
    groups: int = 1
    group_assignment: str = "snake"  # how entrants split across groups (pools)
    brackets: list[Bracket] = field(default_factory=list)
    state: BracketState = BracketState.DRAFT


@dataclass
class Tournament:
    phases: list[Phase]
    participants: list[Participant]
    config: dict[str, Any] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    # Append-only history of *phase-level* acts (draft/publish/advance/revert/edit), which are no
    # single bracket's doing. Per-bracket events stay on the phase's bracket. See
    # AUDIT_LOG_DESIGN.md.
    seq: int = 0  # The seq of the tournament's latest event; see ``Bracket.seq``.

    def __repr__(self) -> str:
        phases = ", ".join(f"{p.id} ({p.format}, {p.state.value})" for p in self.phases)
        return f"<Tournament: {len(self.participants)} participants, phases: {phases}>"

    def __str__(self) -> str:
        """Every phase as text. See :func:`~pybracket.render`."""
        from ..render import render

        return render(self)


@dataclass(frozen=True)
class Ranked:
    """A unified ranked finisher, the output of ``phase_results`` and what a ``SlotRef``
    resolves against. ``group`` records which sub-bracket the finisher came from."""

    participant_id: Any
    rank: int
    group: int = 0


@dataclass
class PhaseSpec:
    """Lightweight authoring form for a phase, passed to ``generate_tournament``.

    Format options ride in ``config`` under the same keys the ``generate_*`` builders take:

    - any standings format: ``tiebreakers`` (a list of ``Tiebreaker`` objects or their specs)
      and ``points_system`` (a ``PointsSystem`` or its spec dict)
    - swiss: ``rounds``, ``pairing_method``, ``allow_bye``, ``accelerated_rounds``
    - round_robin: ``times`` (2 = every pair meets twice, Challonge's "Round Robin 2x")
    - single_elim: ``third_place_match``, ``survivors``
    - double_elim: ``grand_final_reset``, ``survivors``, ``losers_start``, ``drops``
    - gauntlet: ``style``, ``opponent_choice``, ``choice_scope``
    - league: everything ``generate_league`` takes, such as ``matchups`` and ``calendar`` — but a league's divisions are
      ``groups=N`` (they label one shared bracket, not N sub-brackets)

    For every non-league format, ``groups=N`` builds N parallel sub-brackets (pools).
    """

    id: str
    format: str
    groups: int = 1
    entrants: Qualification | None = None  # None for the first phase only
    group_assignment: str = "snake"
    config: dict[str, Any] = field(default_factory=dict)
