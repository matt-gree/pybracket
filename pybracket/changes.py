"""What an operation changed: the rows a caller's database and live clients need to hear about.

Every operation returns a whole new bracket. A caller that stores a projection of it (one row per
match), or pushes updates to spectators, wants only the few matches that moved. This compares
the two versions, so it is right for every operation, including the ones that regenerate the
bracket (``reseed``, the league ``with_*`` transforms), and no operation has to remember to report
what it touched. It costs one equality check per match: about 0.3 ms on a 511-match bracket.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models.audit import Event
from .models.bracket import Bracket
from .models.tournament import Tournament

__all__ = ["BracketChanges", "TournamentChanges", "bracket_changes", "tournament_changes"]


@dataclass(frozen=True)
class BracketChanges:
    """The difference between two versions of one bracket. Ids are in board order."""

    matches_added: tuple[int, ...] = ()
    matches_removed: tuple[int, ...] = ()
    matches_changed: tuple[int, ...] = ()
    participants_added: tuple[Any, ...] = ()
    participants_removed: tuple[Any, ...] = ()
    participants_changed: tuple[Any, ...] = ()
    rounds_changed: bool = False  # the round list itself (a Swiss round paired, a rebuild)
    board_changed: bool = False  # state, format or config
    events: tuple[Event, ...] = ()
    # The history entries ``after`` has past ``before.seq``: the rows to append to an event
    # table. Empty if ``after`` was loaded without its history and the operation recorded
    # nothing, which no public operation does.

    @property
    def matches_touched(self) -> tuple[int, ...]:
        """Every match id to upsert or delete in a per-match projection."""
        return self.matches_added + self.matches_changed + self.matches_removed

    def __bool__(self) -> bool:
        return bool(
            self.matches_touched
            or self.participants_added
            or self.participants_removed
            or self.participants_changed
            or self.rounds_changed
            or self.board_changed
            or self.events
        )


def bracket_changes(before: Bracket, after: Bracket) -> BracketChanges:
    """What changed from ``before`` to ``after``, normally an operation's input and its result.

    Example, inside one database transaction::

        new = pb.report_result(old, match_id, winner_id)
        ch = pb.bracket_changes(old, new)
        moved = None if ch.rounds_changed else ch.matches_added + ch.matches_changed
        upsert_match_rows(pb.match_rows(new, moved))
        delete_match_rows(ch.matches_removed)
        insert_event_rows(ch.events)
    """
    m_added, m_removed, m_changed = _diff(before.matches, after.matches)
    p_added, p_removed, p_changed = _diff(before.participants, after.participants)
    return BracketChanges(
        matches_added=m_added,
        matches_removed=m_removed,
        matches_changed=m_changed,
        participants_added=p_added,
        participants_removed=p_removed,
        participants_changed=p_changed,
        rounds_changed=before.rounds != after.rounds,
        board_changed=(
            before.state != after.state
            or before.format != after.format
            or before.config != after.config
        ),
        events=tuple(e for e in after.events if e.seq > before.seq),
    )


@dataclass(frozen=True)
class TournamentChanges:
    """The difference between two versions of a tournament, phase bracket by phase bracket."""

    brackets: dict[tuple[str, int], BracketChanges]
    # Keyed by (phase id, group index), only for brackets that changed. A bracket that is new
    # (a phase just built) is compared against an empty one, so all its rows count as added.
    brackets_removed: tuple[tuple[str, int], ...] = ()  # a phase reverted to DRAFT drops these
    phases_changed: tuple[str, ...] = ()  # phase state or config
    participants_changed: bool = False
    events: tuple[Event, ...] = ()  # the tournament's own new history entries

    def __bool__(self) -> bool:
        return bool(
            self.brackets
            or self.brackets_removed
            or self.phases_changed
            or self.participants_changed
            or self.events
        )


def tournament_changes(before: Tournament, after: Tournament) -> TournamentChanges:
    """What changed from ``before`` to ``after``, per phase bracket. See :func:`bracket_changes`."""
    old = {(p.id, i): b for p in before.phases for i, b in enumerate(p.brackets)}
    new = {(p.id, i): b for p in after.phases for i, b in enumerate(p.brackets)}
    brackets: dict[tuple[str, int], BracketChanges] = {}
    for key, b in new.items():
        ch = bracket_changes(old[key] if key in old else _empty_like(b), b)
        if ch:
            brackets[key] = ch
    old_phases = {p.id: p for p in before.phases}
    phases_changed = tuple(
        p.id
        for p in after.phases
        if p.id not in old_phases
        or (p.state, p.config) != (old_phases[p.id].state, old_phases[p.id].config)
    )
    return TournamentChanges(
        brackets=brackets,
        brackets_removed=tuple(k for k in old if k not in new),
        phases_changed=phases_changed,
        participants_changed=before.participants != after.participants,
        events=tuple(e for e in after.events if e.seq > before.seq),
    )


def _diff(
    before: list[Any], after: list[Any]
) -> tuple[tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]:
    """(added, removed, changed) ids of two lists of matches or of participants.

    Compares each model's fields as dicts: the same answer as the dataclass ``==``, but in C.
    """
    old = {x.id: x for x in before}
    seen: set[Any] = set()
    added: list[Any] = []
    changed: list[Any] = []
    for x in after:
        k = x.id
        seen.add(k)
        if k not in old:
            added.append(k)
        elif vars(old[k]) != vars(x):
            changed.append(k)
    removed = tuple(k for k in old if k not in seen)
    return tuple(added), removed, tuple(changed)


def _empty_like(b: Bracket) -> Bracket:
    return Bracket(format=b.format, state=b.state, participants=[], matches=[], rounds=[])
