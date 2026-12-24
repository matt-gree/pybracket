"""Filling a phase's seats: who has qualified, which seats still wait, and ties at the cut.

A seat is a finishing position in an earlier phase ("2nd in pool B"), so a bracket's layout is
settled before anyone has played. :func:`resolve` names whoever has earned each seat so far. A seat
whose pool is unfinished, or whose finishers are level across the cut, has nobody yet.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from itertools import groupby
from typing import Any

from ..advancement.placement import get_placements
from ..advancement.queries import is_complete
from ..errors import BracketStateError, ValidationError
from ..formats.league import conference_standings, division_standings, league_conferences
from ..models.bracket import Bracket
from ..models.enums import STANDINGS_FORMATS, AdvancementType
from ..models.participant import Participant
from ..models.standing import Standing
from ..models.tournament import (
    ALL_PLACES,
    EACH_GROUP,
    CutoffTie,
    Phase,
    Ranked,
    SlotRef,
    Tournament,
)
from ..naming.round_names import ordinal
from ..seeding.pool_seeding import qualifier_seed_order
from ..tiebreakers.standings import average_scores, get_standings
from .wiring import all_brackets_complete, divisioned_league, table_phase, table_phases

__all__ = [
    "Field",
    "Seat",
    "Source",
    "awaiting_ids",
    "changed_dependents",
    "phase_results",
    "phase_standings",
    "referencing_phases",
    "resolve",
]


@dataclass(frozen=True)
class Seat:
    """One finishing position. ``group`` is ``None`` for a place across a phase's groups, or those
    of one ``conference``: the ``place``-th overall, the ``place``-th of those outside the top
    ``after`` of their group or, with ``nth``, the n-th best of those who finished ``place``-th."""

    phase: str
    phase_index: int
    group: int | None
    place: int
    nth: int | None = None
    conference: int | None = None
    after: int = 0

    @property
    def uid(self) -> int:
        """The id its placeholder goes by: negative, and the same however often it is worked out."""
        within = 1000 * (0 if self.group is None else self.group + 1) + self.place
        if self.nth is not None:
            within = 500_000 + 1000 * self.place + self.nth
        if self.conference is not None or self.after:  # a range of its own, still within 32 bits
            place = self.place if self.nth is None else 1000 * self.place + self.nth
            conference = 0 if self.conference is None else self.conference + 1
            within = 1_000_000_000 + 100_000 * conference + 10_000 * self.after + place
        return -((self.phase_index + 1) * 1_000_000 + within)

    @property
    def label(self) -> str:
        where = self.phase if self.conference is None else f"{self.phase} C{self.conference}"
        if self.nth is not None:
            return f"{where} {ordinal(self.place)}s#{self.nth}"
        if self.after:
            return f"{where} wild card #{self.place}"
        if self.group is not None:
            return f"{where} G{self.group}#{self.place}"
        return f"{where} #{self.place}" if self.conference is None else f"{where}#{self.place}"

    def placeholder(self) -> Participant:
        stats = {
            "origin_phase": self.phase, "origin_group": self.group, "origin_place": self.place,
            **({"origin_nth": self.nth} if self.nth is not None else {}),
            **({"origin_conference": self.conference} if self.conference is not None else {}),
            **({"origin_after": self.after} if self.after else {}), "placeholder": True,
        }
        return Participant(id=self.uid, seed=self.place, name=self.label, stats=stats)


@dataclass
class Field:
    """A phase's entrants in seed order, as far as they are known."""

    seats: list[Seat] = field(default_factory=list)
    who: dict[Seat, Participant] = field(default_factory=dict)  # only the seats already earned
    ties: list[CutoffTie] = field(default_factory=list)
    pool_of: dict[Any, Any] = field(default_factory=dict)  # by id, placeholders included
    rank_of: dict[Any, int] = field(default_factory=dict)  # place in that pool, from 0
    # For the entrants of one Swiss table, who played whom there, and everyone's record.
    met: set[frozenset[Any]] = field(default_factory=set)
    record_of: dict[Any, tuple[Any, ...]] = field(default_factory=dict)

    @property
    def entrants(self) -> list[Participant]:
        return [self.who[s] if s in self.who else s.placeholder() for s in self.seats]

    @property
    def waiting(self) -> list[int]:
        return [s.uid for s in self.seats if s not in self.who]


def awaiting_ids(phase: Phase) -> set[Any]:
    """The placeholders still sitting in a phase that was opened early."""
    return {uid for b in phase.brackets for uid in b.config.get("awaiting", ())}


# --------------------------------------------------------------------------------------
# What a source phase has decided
# --------------------------------------------------------------------------------------


def _index_of(t: Tournament, name: str) -> int:
    """A phase's number, for its placeholders' ids. Combined tables are numbered from 300."""
    index = {p.id: i for i, p in enumerate(t.phases)}
    if name in index:
        return index[name]
    refs = {r.phase for p in t.phases if p.entrants is not None for r in p.entrants.refs}
    return 300 + sorted((refs | {name}) - index.keys()).index(name)


# Cohorts best first, each a run of ``(place, who)`` that nothing separates.
Ranking = list[list[tuple[int, Participant]]]


class Source:
    """One earlier phase, read group by group. A cohort is a run of finishers who are level.

    Skip-and-promote: somebody who withdrew doesn't qualify, and the next finisher moves up.
    ``keep`` names those who hold their place regardless, because they were seated already.
    """

    def __init__(self, t: Tournament, phase_id: str, keep: Iterable[Any] = ()) -> None:
        self.phase = table_phase(t, phase_id)
        self.index = _index_of(t, phase_id)
        if not self.phase.brackets:
            raise BracketStateError(
                f"Cannot draw from phase {phase_id!r}: its brackets are not built yet."
            )
        self.league = divisioned_league(self.phase)
        self.known = {p.id: p for b in self.phase.brackets for p in b.participants}
        self.known.update({p.id: p for p in t.participants})
        self.gone = {p.id for p in self.known.values() if p.withdrawn} - set(keep)
        self.orders: list[list[Any]] = t.config.get("tie_orders", {}).get(phase_id, [])
        self._groups: dict[int, list[list[Participant]]] = {}
        self._across: dict[int | None, Ranking] = {}

    @property
    def group_count(self) -> int:
        if self.league is not None:
            return len(self.league.config["divisions"])
        return len(self.phase.brackets)

    def finished(self, group: int | None = None) -> bool:
        if group is None or self.league is not None:
            return all_brackets_complete(self.phase)
        return is_complete(self.phase.brackets[group])

    def members(self, group: int | None) -> list[Any]:
        if group is None:
            return [pid for g in range(self.group_count) for pid in self.members(g)]
        if self.league is not None:
            return list(self.league.config["divisions"][group])
        return [p.id for p in self.phase.brackets[group].participants]

    def within(self, conference: int | None) -> list[int]:
        """The groups of a conference, or all of them."""
        if conference is None:
            return list(range(self.group_count))
        conferences = [] if self.league is None else league_conferences(self.league)
        if not 0 <= conference < len(conferences):
            raise ValidationError(
                f"Phase {self.phase.id!r} has no conference {conference} (it has "
                f"{len(conferences)})."
            )
        return conferences[conference]

    def leavers(self, groups: Iterable[int]) -> list[Participant]:
        """Those who withdrew, best seed first."""
        gone = [self.known[pid] for g in groups for pid in self.members(g) if pid in self.gone]
        return sorted(gone, key=lambda p: p.seed)

    def size(self, group: int | None) -> int:
        """How many can still qualify from there: the finishers, or before that whoever is left."""
        if group is None:
            return sum(self.size(g) for g in range(self.group_count))
        if self.finished(group):
            return len(self.finishers(group))
        return len(self.members(group)) - len(self.leavers([group]))

    def cohorts(self, group: int) -> list[list[Participant]]:
        """A finished group's finishers in order, those who are level kept together."""
        if group not in self._groups:
            self._groups[group] = self._separate(self._level(self._ranks(group)))
        return self._groups[group]

    def finishers(self, group: int) -> list[Participant]:
        return [p for cohort in self.cohorts(group) for p in cohort]

    def across(self, conference: int | None = None) -> Ranking:
        """Every group's finishers as one ranking, as cohorts of ``(place in group, who)``.

        By place first, so no runner-up is above a pool winner. Those who finished in the same
        place are compared on their records per match, since pools can differ in size, or on the
        table they share if they are a league's divisions.
        """
        if conference not in self._across:
            self._across[conference] = self._rank_across(self.within(conference))
        return self._across[conference]

    def overall(self, conference: int | None = None, after: int = 0) -> Ranking:
        """:meth:`across`, except that a league's divisions already share one table.

        ``after`` leaves out the top so many of each group.
        """
        groups = self.within(conference)
        if self.league is None:
            return [cohort for cohort in self.across() if cohort[0][0] > after]
        top = {p.id for g in groups for p in self.finishers(g)[:after]} if after else set()
        return _places(
            self._on_table([pid for g in groups for pid in self.members(g) if pid not in top])
        )

    def _on_table(self, ids: list[Any]) -> list[list[Participant]]:
        assert self.league is not None
        rows = [(s.participant_id, s.rank) for s in get_standings(self.league, ids)]
        return self._separate(self._level(rows))

    def _rank_across(self, groups: list[int]) -> Ranking:
        scores: dict[Any, tuple[float, ...]] = {}
        for b in self.phase.brackets if self.league is None else ():
            if b.format in STANDINGS_FORMATS:
                scores.update(average_scores(b))
        bands: dict[int, list[Participant]] = {}
        for g in groups:
            for i, p in enumerate(self.finishers(g), start=1):
                bands.setdefault(i, []).append(p)
        out: Ranking = []
        for place, band in sorted(bands.items()):
            if self.league is not None:
                shared = self._on_table([p.id for p in band])
                out += [[(place, p) for p in cohort] for cohort in shared]
                continue
            ranked = sorted(band, key=lambda p: (tuple(-x for x in scores.get(p.id, ())), p.seed))
            level = [list(run) for _, run in groupby(ranked, key=lambda p: scores.get(p.id, ()))]
            out += [[(place, p) for p in cohort] for cohort in self._separate(level)]
        return out

    def _ranks(self, group: int) -> list[tuple[Any, Any]]:
        """``(id, tie key)`` best first. Neighbours with the same key could not be separated."""
        if self.league is not None:
            return [(s.participant_id, s.rank) for s in division_standings(self.league, group)]
        b = self.phase.brackets[group]
        if b.format in STANDINGS_FORMATS:
            return [(s.participant_id, s.rank) for s in get_standings(b)]
        placed = sorted(get_placements(b), key=lambda pl: pl.position)
        return [(pl.participant_id, pl.position_label) for pl in placed]

    def _level(self, rows: list[tuple[Any, Any]]) -> list[list[Participant]]:
        there = [(tied, self.known[pid]) for pid, tied in rows if pid not in self.gone]
        return [[p for _, p in run] for _, run in groupby(there, key=lambda row: row[0])]

    def _separate(self, cohorts: list[list[Participant]]) -> list[list[Participant]]:
        """Split a level cohort the organizer has put in order (see ``break_tie``)."""
        out: list[list[Participant]] = []
        for cohort in cohorts:
            ids = {p.id: p for p in cohort}
            order = next((o for o in self.orders if len(o) > 1 and set(o) == set(ids)), None)
            out += [cohort] if order is None else [[ids[pid]] for pid in order]
        return out


# --------------------------------------------------------------------------------------
# Resolving a phase's seats
# --------------------------------------------------------------------------------------


def resolve(
    t: Tournament,
    phase: Phase,
    *,
    seed_ties: bool = False,
    blank: bool = False,
    seated: Iterable[Any] | None = None,
) -> Field:
    """Who has earned each of a phase's seats so far, in seed order.

    Ties across the cut are always reported. With ``seed_ties`` the better seed also takes the
    seat, and otherwise it waits. ``blank`` leaves every seat unnamed, for a preview.

    ``seated`` is who the phase already holds, for one that has been built. They keep their places
    even if they have withdrawn since. A place nobody is left to fill goes to a player who
    withdrew, so that whoever is drawn against it has a forfeit rather than nobody.
    """
    assert phase.entrants is not None
    known: dict[str, Source] = {}

    def seats(refs: list[SlotRef]) -> list[Seat]:
        out: list[Seat] = []
        for ref in refs:
            if ref.phase not in known:
                known[ref.phase] = Source(t, ref.phase, keep=seated or ())
            found = _expand(ref, known[ref.phase], strict=seated is None)
            out += [s for s in found if s not in out]
        return out

    given = seats(phase.entrants.sources)
    spares = [] if blank else [s for s in seats(phase.entrants.spares) if s not in given]
    while True:
        out = _resolve_seats(phase, given, known, seed_ties, blank, seated is not None)
        second = _earned_twice(out, given) if spares else None
        if second is None:
            return out
        given = [s for s in given if s != second] + [spares.pop(0)]


def _earned_twice(out: Field, given: list[Seat]) -> Seat | None:
    """A seat whose holder already has one listed before it."""
    holders: set[Any] = set()
    for s in given:
        if s in out.who:
            if out.who[s].id in holders:
                return s
            holders.add(out.who[s].id)
    return None


def _resolve_seats(
    phase: Phase,
    given: list[Seat],
    known: dict[str, Source],
    seed_ties: bool,
    blank: bool,
    use_leavers: bool,
) -> Field:
    assert phase.entrants is not None
    sources = {s.phase: known[s.phase] for s in given}
    # A single bracket starts from pure seeding, and keeps pool-mates apart by its own shape.
    rotate = phase.entrants.seeding == "snake" and not seats_one_bracket(phase)
    out = Field(seats=_seed_order(given, phase.entrants.seeding, rotate))
    for phase_id, source in sources.items():
        if not blank:
            mine = [s for s in given if s.phase == phase_id]
            _name(out, source, mine, seed_ties, use_leavers)
    for s in given:
        if s in out.who:
            continue
        # Nobody knows which pool a place across pools will come from, so it is its own.
        out.pool_of[s.uid] = s if s.group is None else (s.phase, s.group)
        out.rank_of[s.uid] = 0 if s.group is None and s.nth is None else s.place - 1
    if len(sources) == 1 and not blank:
        [source] = sources.values()
        if source.group_count == 1 and source.phase.format == "swiss" and source.finished():
            _name_opponents(out, source.phase.brackets[0])
    return out


def _name_opponents(out: Field, swiss: Bracket) -> None:
    """Who has already played whom. A match nobody turned up for doesn't count."""
    out.met = {
        frozenset((m.participant1_id, m.participant2_id))
        for m in swiss.matches
        if m.advancement_type in (AdvancementType.RESULT, AdvancementType.DRAW)
    }
    out.record_of = {
        s.participant_id: (s.no_show, s.wins, s.losses, s.draws) for s in get_standings(swiss)
    }


def _expand(ref: SlotRef, source: Source, *, strict: bool) -> list[Seat]:
    """The seats a reference stands for."""
    def seat(group: int | None, place: int, nth: int | None = None) -> Seat:
        return Seat(ref.phase, source.index, group, place, nth, ref.conference, ref.after)

    if ref.nth is not None:
        deep_enough = [g for g in source.within(ref.conference) if source.size(g) >= ref.place]
        if strict and not 1 <= ref.nth <= len(deep_enough):
            raise ValidationError(
                f"No {seat(None, ref.place, ref.nth).label!r}: {len(deep_enough)} of "
                f"{ref.phase!r}'s groups have a {ordinal(ref.place)} place."
            )
        return [seat(None, ref.place, ref.nth)]
    if ref.conference is not None or ref.after:
        inside = source.within(ref.conference)
        sizes = [source.size(g) if strict else len(source.members(g)) for g in inside]
        size = sum(max(0, n - ref.after) for n in sizes)
        if strict and ref.place != ALL_PLACES and not 1 <= ref.place <= size:
            raise ValidationError(f"No {seat(None, ref.place).label!r}: there are only {size}.")
        ks = range(1, size + 1) if ref.place == ALL_PLACES else [ref.place]
        return [seat(None, k) for k in ks]
    groups: list[int | None] = [ref.group]
    if ref.group == EACH_GROUP:
        groups = list(range(source.group_count))
    elif ref.group is None and source.group_count == 1:
        groups = [0]
    out: list[Seat] = []
    for g in groups:
        if g is not None and not 0 <= g < source.group_count:
            raise ValidationError(f"Phase {ref.phase!r} has no group {g}.")
        size = source.size(g) if strict else len(source.members(g))
        if strict and ref.place != ALL_PLACES and not 1 <= ref.place <= size:
            where = f"{ref.phase!r}" if g is None else f"{ref.phase!r} group {g}"
            raise ValidationError(f"SlotRef place {ref.place} exceeds size {size} of {where}.")
        out += [seat(g, k) for k in (range(1, size + 1) if ref.place == ALL_PLACES else [ref.place])]
    return out


def seats_one_bracket(phase: Phase) -> bool:
    """Whether a phase is a single elimination bracket of either kind, rather than several."""
    return phase.groups == 1 and phase.format in ("single_elim", "double_elim")


def _seed_order(given: list[Seat], seeding: str, rotate: bool) -> list[Seat]:
    """Place by place across the groups. Places decided across groups come after, best first."""
    if seeding == "manual":
        return given
    by_group: dict[tuple[str, int], list[Seat]] = {}
    for s in given:
        if s.group is not None:
            by_group.setdefault((s.phase, s.group), []).append(s)
    ranked = [sorted(seats, key=lambda s: s.place) for seats in by_group.values()]
    deepest = max((len(seats) for seats in ranked), default=0)
    order = qualifier_seed_order(ranked, deepest, snake_shuffle=rotate)
    across = [s for s in given if s.group is None]
    return order + sorted(
        across, key=lambda s: (s.phase_index, s.after, s.place, s.nth or 0, s.conference or 0)
    )


def _name(
    out: Field, source: Source, seats: list[Seat], seed_ties: bool, use_leavers: bool
) -> None:
    """Fill in who holds each of one source phase's seats, and report the ties among them."""
    phase_id = source.phase.id
    settled = [g for g in range(source.group_count) if source.finished(g)]
    in_groups = [s for s in seats if s.group is not None]
    overall = [s for s in seats if s.group is None and s.nth is None]
    of_place = [s for s in seats if s.nth is not None]

    named: dict[Seat, Participant] = {}
    for s in in_groups:
        if s.group in settled:
            _pick(named, s, source.finishers(s.group or 0), s.place)
    rankings: dict[tuple[bool, int | None, int], Ranking] = {}
    if source.finished():
        for s in overall:
            key = (False, s.conference, s.after)
            if key not in rankings:
                rankings[key] = source.overall(s.conference, s.after)
            _pick(named, s, [p for cohort in rankings[key] for _, p in cohort], s.place)
        for s in of_place:
            rankings[True, s.conference, 0] = ranking = source.across(s.conference)
            level = [p for cohort in ranking for place, p in cohort if place == s.place]
            _pick(named, s, level, s.nth or 1)

    through = {p.id for p in named.values()}
    if use_leavers:  # a seat with nobody left to earn it goes to somebody who withdrew
        for s in seats:
            decided = source.finished(s.group) and s not in named
            groups = source.within(s.conference) if s.group is None else [s.group]
            spare = [p for p in source.leavers(groups) if p not in named.values()]
            if decided and spare:
                named[s] = spare[0]
    unsure: set[Any] = set()
    compared = bool(rankings) and (source.league is None or bool(of_place))
    for g in settled:
        ranking = _places(source.cohorts(g))
        if not compared and not any(s.group == g for s in in_groups):
            # Inside a division, all that matters is who finished high enough not to need a wild card.
            cuts = {s.after for s in overall if g in source.within(s.conference)}
            ranking = [c for c in ranking if any(c[0][0] <= n < c[0][0] + len(c) - 1 for n in cuts)]
        _find_ties(out, CutoffTie(phase_id, g, 0, (), 0), ranking, through, unsure)
    unsettled_pool = bool(unsure)
    for (_, conference, _), ranking in rankings.items():
        _find_ties(
            out, CutoffTie(phase_id, None, 0, (), 0, conference), ranking, through, unsure
        )

    for s, p in named.items():
        # A tie inside a pool can change who is compared across pools, so those seats all wait.
        if seed_ties or not (p.id in unsure or (s.group is None and unsettled_pool)):
            out.who[s] = p
    for g in settled:
        for i, p in enumerate(source.finishers(g)):
            out.pool_of[p.id], out.rank_of[p.id] = (phase_id, g), i
    if source.league is not None:  # one table, so meeting your own division again is no rematch
        shared = overall + [s for s in of_place if s.conference is not None]
        out.pool_of.update({named[s].id: s for s in shared if s in named})


def _pick(
    named: dict[Seat, Participant], seat: Seat, ranked: list[Participant], place: int
) -> None:
    if place <= len(ranked):
        named[seat] = ranked[place - 1]


def _places(cohorts: list[list[Participant]]) -> Ranking:
    out: Ranking = []
    place = 1
    for cohort in cohorts:
        out.append([(place, p) for p in cohort])
        place += len(cohort)
    return out


def _find_ties(
    out: Field, where: CutoffTie, ranking: Ranking, through: set[Any], unsure: set[Any]
) -> None:
    """Report each cohort only some of which goes through, as a tie like ``where``."""
    for cohort in ranking:
        ids = [p.id for _, p in cohort]
        seats = sum(pid in through for pid in ids)
        if 0 < seats < len(ids):
            unsure.update(ids)
            tie = replace(where, place=cohort[0][0], participant_ids=tuple(ids), seats=seats)
            # The same players level inside their pool and across pools are one tie, not two.
            if not any(set(x.participant_ids) == set(ids) for x in out.ties):
                out.ties.append(tie)


# --------------------------------------------------------------------------------------
# Whether a change upstream disturbs a phase built from it
# --------------------------------------------------------------------------------------


def referencing_phases(t: Tournament, phase_id: str) -> list[Phase]:
    """Phases whose entrants directly reference ``phase_id``, or a table it counts in."""
    counted = {p.id for p in table_phases(t, phase_id)}
    return [
        p
        for p in t.phases
        if p.entrants is not None
        and any(counted & {x.id for x in table_phases(t, s.phase)} for s in p.entrants.refs)
    ]


def changed_dependents(before: Tournament, after: Tournament, phase_id: str) -> list[str]:
    """The phases built from ``phase_id`` whose seated players a change to it would disturb.

    A seat still waiting for its player can't be disturbed, so pools go on being played, corrected
    and ended while a bracket opened early is under way. A preview holds nobody.
    """
    out: list[str] = []
    for p in referencing_phases(before, phase_id):
        if not p.brackets or any(b.config.get("preview") for b in p.brackets):
            continue
        waiting = awaiting_ids(p)
        stranded = not waiting and not all_brackets_complete(table_phase(after, phase_id))
        was, now = _seated(before, p, waiting), _seated(after, p, waiting)
        if p.format == "league" and p.group_assignment == "same":
            # Its groups and its matches don't depend on the order they finished in before.
            was, now = sorted(was, key=str), sorted(now, key=str)
        if stranded or was != now:
            out.append(p.id)
    return out


def _seated(t: Tournament, phase: Phase, waiting: set[Any]) -> list[Any]:
    holding = {p.id for b in phase.brackets for p in b.participants}
    f = resolve(t, phase, seed_ties=True, seated=holding)
    return [f.who[s].id if s in f.who and s.uid not in waiting else s.uid for s in f.seats]


# --------------------------------------------------------------------------------------
# Results as the caller sees them
# --------------------------------------------------------------------------------------


def phase_results(t: Tournament, phase_id: str, group: int | None = None) -> list[Ranked]:
    """Ranked finishers of a phase, overall (``group=None``) or for one group.

    A group ranks on its standings, or an elimination on its placements. Overall, groups are
    compared place by place: every group's winner, then every runner-up, those who finished in the
    same place ordered on their record per match and then by seed. ``rank`` is always the finisher's
    rank in their own group. A league's divisions share one table, so overall is that table.

    Only meaningful once the brackets are complete.
    """
    phase = table_phase(t, phase_id)
    league = divisioned_league(phase)
    if group is not None and league is not None:
        return [
            Ranked(s.participant_id, s.rank, group) for s in division_standings(league, group)
        ]
    if group is not None or len(phase.brackets) < 2:
        return [
            r for i, b in enumerate(phase.brackets) if group in (None, i)
            for r in _group_results(b, i)
        ]
    rows = {r.participant_id: r for i, b in enumerate(phase.brackets) for r in _group_results(b, i)}
    return [rows[p.id] for cohort in Source(t, phase_id, keep=rows).across() for _, p in cohort]


def phase_standings(
    t: Tournament,
    phase_id: str,
    group: int | None = None,
    *,
    conference: int | None = None,
) -> list[Standing]:
    """A phase's table, for one group (a league's division) or conference if given.

    ``"spring+fall"`` is one table over the matches of both phases, for everyone in the last of
    them. It uses the last one's tiebreakers and divisions, and both must give the same points.
    Points adjusted in either count.
    """
    phase = table_phase(t, phase_id)
    if not phase.brackets:
        raise BracketStateError(f"Phase {phase_id!r} has no table yet: it hasn't been built.")
    if group is not None and conference is not None:
        raise ValidationError("Pass a group or a conference, not both.")
    if phase.format not in STANDINGS_FORMATS:
        raise ValidationError(f"Phase {phase_id!r} is a {phase.format}, which has no table.")
    if conference is not None:
        return conference_standings(phase.brackets[0], conference)
    if (league := divisioned_league(phase)) is not None and group is not None:
        return division_standings(league, group)
    if group is None and len(phase.brackets) > 1:
        raise ValidationError(f"Phase {phase_id!r} has a table per group, so pass group=.")
    if not 0 <= (group or 0) < len(phase.brackets):
        raise ValidationError(f"Phase {phase_id!r} has no group {group}.")
    return get_standings(phase.brackets[group or 0])


def _group_results(bracket: Bracket, group: int) -> list[Ranked]:
    if bracket.format in STANDINGS_FORMATS:
        return [Ranked(s.participant_id, s.rank, group) for s in get_standings(bracket)]
    placements = sorted(get_placements(bracket), key=lambda pl: pl.position)
    return [Ranked(pl.participant_id, pl.position, group) for pl in placements]
