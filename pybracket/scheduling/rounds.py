"""Which round each match is played in.

A round is one or more slots, and a team plays at most once in a slot, so a schedule is a way of
giving every match a slot where both teams are free. Three steps:

1. ``_Plan.outline`` puts matches where a person would: round robins in their usual order, matches
   between divisions in rounds of their own.
2. ``_Plan.place`` finds a slot for any match left over, moving others out of the way.
3. ``_Plan.polish`` trades slots between matches while that suits the organizer's preferences better.

An ordinary season is finished by the first step. The other two are what let any set of matchups
work with any calendar.
"""

from __future__ import annotations

import random
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..errors import ValidationError
from ..models.season import Calendar

__all__ = ["schedule_rounds", "Placed", "SPARE_ROUNDS"]

_FREE, _SHUT = -1, -2
_TRIES = 4
SPARE_ROUNDS = 12


@dataclass(frozen=True)
class Placed:
    """One match with its round. ``pinned`` is a match the calendar fixed, whose first team hosts."""

    round: int
    first: Any
    second: Any
    pinned: bool = False


def schedule_rounds(
    rosters: list[list[Any]],
    meetings: Counter[tuple[Any, Any]],
    calendar: Calendar,
    *,
    seed: int = 0,
    start: int = 1,
    spare: int = SPARE_ROUNDS,
) -> list[Placed]:
    """Give every meeting a round.

    ``start`` is the first round that may be used, and ``spare`` how many rounds more than the
    fewest imaginable to try before giving up, when the calendar doesn't set the season's length.
    """
    if calendar.open:
        return [Placed(start, a, b) for (a, b), n in meetings.items() for _ in range(n)]
    teams = [pid for roster in rosters for pid in roster]
    _check(teams, meetings, calendar, start)
    if calendar.rounds is not None:
        lengths: Iterable[int] = (calendar.rounds,)
    else:
        least = _shortest(rosters, meetings, calendar, start)
        lengths = range(least, least + spare + 1)
    for last in lengths:
        for attempt in range(_TRIES):
            plan = _Plan(rosters, meetings, calendar, start, last, random.Random(seed * 97 + attempt))
            plan.outline(rough=attempt > 1)
            if plan.place():
                plan.polish()
                return plan.result()
    raise ValidationError(
        f"No schedule fits these matches into {calendar.rounds} rounds. Add rounds, let teams play "
        "more than once a round, or loosen the rounds they can't play."
        if calendar.rounds is not None
        else "No schedule fits these matches around the rounds teams can't play."
    )


# --------------------------------------------------------------------------------------
# What can be ruled out before trying
# --------------------------------------------------------------------------------------


def _shut_rounds(calendar: Calendar) -> dict[Any, set[int]]:
    out: dict[Any, set[int]] = {}
    for team, rounds in calendar.unavailable:
        out.setdefault(team, set()).update(rounds)
    return out


def _check(
    teams: list[Any], meetings: Counter[tuple[Any, Any]], calendar: Calendar, start: int
) -> None:
    known, away = set(teams), _shut_rounds(calendar)
    if strangers := [t for t in away if t not in known]:
        raise ValidationError(f"unavailable names {strangers[0]!r}, who isn't in this league.")
    load: Counter[tuple[int, Any]] = Counter()
    for number, home, visitor in calendar.fixed:
        for team in (home, visitor):
            load[number, team] += 1
            if number in away.get(team, ()):
                raise ValidationError(f"{team!r} has a match fixed in round {number}, but can't play then.")
            if load[number, team] > calendar.per_round:
                raise ValidationError(f"{team!r} has too many matches fixed in round {number}.")
        if number in calendar.off_rounds:
            raise ValidationError(f"Round {number} is an off round, but has a match fixed in it.")
        if number < start or (calendar.rounds is not None and number > calendar.rounds):
            raise ValidationError(f"A match is fixed in round {number}, outside the season.")
    if calendar.rounds is None:
        return
    playable = [w for w in range(start, calendar.rounds + 1) if w not in calendar.off_rounds]
    matches: Counter[Any] = Counter()
    for (a, b), times in meetings.items():
        matches[a] += times
        matches[b] += times
    for team in teams:
        room = calendar.per_round * sum(w not in away.get(team, ()) for w in playable)
        if matches[team] > room:
            raise ValidationError(
                f"{team!r} has {matches[team]} matches but can play at most {room} in "
                f"{calendar.rounds} rounds."
            )


def _shortest(
    rosters: list[list[Any]], meetings: Counter[tuple[Any, Any]], calendar: Calendar, start: int
) -> int:
    """The fewest rounds that could possibly be enough."""
    away = _shut_rounds(calendar)
    matches: Counter[Any] = Counter()
    within = [0] * len(rosters)
    div = {pid: d for d, roster in enumerate(rosters) for pid in roster}
    for (a, b), times in meetings.items():
        matches[a] += times
        matches[b] += times
        if div[a] == div[b]:
            within[div[a]] += times
    slots = _ceil(sum(meetings.values()), len(div) // 2)
    for roster, played in zip(rosters, within, strict=True):
        if played:
            slots = max(slots, _ceil(played, len(roster) // 2))
    need = _ceil(slots, calendar.per_round)
    last = max((f[0] for f in calendar.fixed), default=0)
    number = start - 1
    left = {t: n for t, n in matches.items() if n}
    while need > 0 or left:
        number += 1
        if number > start + 2000:  # pragma: no cover - nobody is away for good without rounds=
            raise ValidationError("Someone is never available to play.")
        if number in calendar.off_rounds:
            continue
        need -= 1
        for team in list(left):
            if number not in away.get(team, ()):
                left[team] -= calendar.per_round
                if left[team] <= 0:
                    del left[team]
    return max(number, last, start)


def _ceil(a: int, b: int) -> int:
    return -(-a // b)


# --------------------------------------------------------------------------------------
# The schedule under construction
# --------------------------------------------------------------------------------------


class _Plan:
    def __init__(
        self,
        rosters: list[list[Any]],
        meetings: Counter[tuple[Any, Any]],
        calendar: Calendar,
        start: int,
        last: int,
        rng: random.Random,
    ) -> None:
        self.teams = [pid for roster in rosters for pid in roster]
        self.number = {pid: i for i, pid in enumerate(self.teams)}
        self.rosters = [[self.number[pid] for pid in roster] for roster in rosters]
        div = [d for d, roster in enumerate(rosters) for _ in roster]
        self.calendar, self.rng = calendar, rng
        rounds = [w for w in range(start, last + 1) if w not in calendar.off_rounds]
        self.round_of = [w for w in rounds for _ in range(calendar.per_round)]
        self.slots = len(self.round_of)

        self.a: list[int] = []
        self.b: list[int] = []
        self.of_pair: dict[tuple[int, int], list[int]] = {}
        for (x, y), times in meetings.items():
            pair = tuple(sorted((self.number[x], self.number[y])))
            for _ in range(times):
                self.of_pair.setdefault(pair, []).append(len(self.a))  # type: ignore[arg-type]
                self.a.append(pair[0])
                self.b.append(pair[1])
        self.across = [div[a] != div[b] for a, b in zip(self.a, self.b, strict=True)]
        self.slot = [_FREE] * len(self.a)
        self.at = [[_FREE] * self.slots for _ in self.teams]
        self.size = [0] * self.slots
        self.pinned: dict[int, tuple[Any, Any]] = {}

        for team, shut in _shut_rounds(calendar).items():
            for s, number in enumerate(self.round_of):
                if number in shut:
                    self.at[self.number[team]][s] = _SHUT
        for number, home, visitor in calendar.fixed:
            pair = tuple(sorted((self.number[home], self.number[visitor])))
            m = next(m for m in self.of_pair[pair] if self.slot[m] == _FREE)  # type: ignore[index]
            s = next(s for s, w in enumerate(self.round_of) if w == number and self.fits(m, s))
            self.put(m, s)
            self.pinned[m] = (home, visitor)
        self.across_round = self._interleague_slots()
        self.gap = self._gap()

    # ---- the board ------------------------------------------------------------------------

    def fits(self, m: int, s: int) -> bool:
        return self.at[self.a[m]][s] == _FREE and self.at[self.b[m]][s] == _FREE

    def put(self, m: int, s: int) -> None:
        self.slot[m] = s
        self.at[self.a[m]][s] = self.at[self.b[m]][s] = m
        self.size[s] += 1

    def lift(self, m: int) -> None:
        s = self.slot[m]
        self.at[self.a[m]][s] = self.at[self.b[m]][s] = _FREE
        self.slot[m] = _FREE
        self.size[s] -= 1

    # ---- preferences ----------------------------------------------------------------------

    def _interleague_slots(self) -> list[bool] | None:
        """Which slots are for matches between divisions, or None if they may go anywhere."""
        total, wanted = sum(self.across), self.calendar.interleague
        if not total or total == len(self.across) or wanted == "mixed":
            return None
        if not isinstance(wanted, str):
            return [w in wanted for w in self.round_of]
        inside = max(
            _ceil(sum(not x and self.a[m] in set(roster) for m, x in enumerate(self.across)),
                  max(1, len(roster) // 2))
            for roster in self.rosters
        )
        own = max(0, self.slots - inside)
        if wanted == "start":
            return [s < own for s in range(self.slots)]
        if wanted == "end":
            return [s >= self.slots - own for s in range(self.slots)]
        # Spread: division rounds evenly spaced and the last of them closing the season.
        division = {_ceil(self.slots * (i + 1), inside) - 1 for i in range(inside)} if own else set()
        return [own > 0 and s not in division for s in range(self.slots)]

    def _gap(self) -> int:
        """How many rounds to leave between two meetings of the same teams."""
        if self.calendar.rematch_gap is not None:
            return self.calendar.rematch_gap
        most = max((len(ms) for ms in self.of_pair.values()), default=1)
        length = self.round_of[-1] - self.round_of[0] + 1 if self.round_of else 1
        return max(1, length // (2 * most)) if most > 1 else 1

    def cost_of_pair(self, m: int) -> float:
        same = self.of_pair[self.a[m], self.b[m]]
        if len(same) < 2:
            return 0.0
        rounds = sorted(self.round_of[self.slot[x]] for x in same if self.slot[x] != _FREE)
        short = (self.gap - (y - x) for x, y in zip(rounds, rounds[1:], strict=False))
        return 4.0 * sum(v for v in short if v > 0)

    def cost_of_team(self, t: int) -> float:
        """Rounds in a row without a match, counted only where the team could have played."""
        row, each = self.at[t], self.calendar.per_round
        if _FREE not in row:
            return 0.0
        if each == 1:
            off = [s for s, m in enumerate(row) if m == _FREE]
        else:
            parts = [row[s : s + each] for s in range(0, self.slots, each)]
            off = [i for i, part in enumerate(parts) if max(part) < 0 and _SHUT not in part]
        cost, run = 0.0, 0
        for earlier, later in zip(off, off[1:], strict=False):
            run = run + 1 if later == earlier + 1 else 0
            cost += run
        return cost

    def misplaced(self, m: int, s: int) -> float:
        if self.across_round is None:
            return 0.0
        return 3.0 if self.across[m] != self.across_round[s] else 0.0

    # ---- step one: where a person would put them ------------------------------------------

    def outline(self, rough: bool = False) -> None:
        if rough:
            return  # start from nothing: an earlier outline led nowhere
        inside = [s for s in range(self.slots) if not (self.across_round and self.across_round[s])]
        for roster in self.rosters:
            self._round_robin(roster, inside)
        # Then matches between divisions: their own rounds first, best of each division first.
        between = [m for m, x in enumerate(self.across) if x and self.slot[m] == _FREE]
        order = list(range(self.slots))
        if self.across_round is not None:
            order.sort(key=lambda s: not self.across_round[s])  # type: ignore[index]
        for m in between:
            s = next((s for s in order if self.fits(m, s)), None)
            if s is not None:
                self.put(m, s)

    def _round_robin(self, roster: list[int], slots: list[int]) -> None:
        """The usual order of play, as many times over as the teams meet, one slot after another."""
        ring: list[int | None] = list(roster)
        if len(ring) % 2:
            ring.append(None)
        n, used = len(ring), iter(slots)
        legs = max((len(ms) for (a, _), ms in self.of_pair.items() if a in roster), default=0)
        once = []
        for _ in range(n - 1):
            once.append([(ring[i], ring[n - 1 - i]) for i in range(n // 2)])
            ring = [ring[0], ring[-1], *ring[1:-1]]
        for leg in range(legs):
            # Four teams playing the second half in the same order can't help but give somebody
            # three in a row at home. Trading its last two rounds avoids that.
            order = [once[0], once[2], once[1]] if n == 4 and leg % 2 else once
            for pairs in order:
                found = []
                for x, y in pairs:
                    if x is not None and y is not None:
                        same = self.of_pair.get((min(x, y), max(x, y)), ())
                        found += [m for m in same if self.slot[m] == _FREE][:1]
                if not found:
                    continue
                s = next(used, None)
                if s is None:
                    return
                for m in found:
                    if self.fits(m, s):
                        self.put(m, s)

    # ---- step two: a slot for everything --------------------------------------------------

    def place(self) -> bool:
        """Place what is left, trading or moving other matches where nothing is free."""
        waiting = deque(m for m, s in enumerate(self.slot) if s == _FREE)
        if any(all(self.at[self.a[m]][s] == _SHUT or self.at[self.b[m]][s] == _SHUT
                   for s in range(self.slots)) for m in waiting):
            return False
        held: dict[tuple[int, int], int] = {}
        budget = 300 + 20 * len(self.a)
        for step in range(budget):
            if not waiting:
                return True
            m = waiting.popleft()
            open_slots = [s for s in range(self.slots) if self.fits(m, s)]
            if open_slots:
                self.put(m, min(open_slots, key=lambda s: (self.misplaced(m, s), self.size[s])))
            elif not self._by_trade(m):
                waiting.extend(self._by_force(m, held, step))
        return not waiting

    def _by_trade(self, m: int) -> bool:
        """Free a slot by swapping two slots along the chain of matches that links them."""
        u, v = self.a[m], self.b[m]
        free_u = [s for s in range(self.slots) if self.at[u][s] == _FREE]
        free_v = [s for s in range(self.slots) if self.at[v][s] == _FREE]
        self.rng.shuffle(free_u)
        self.rng.shuffle(free_v)
        for s in free_u[:6]:
            if self.at[v][s] == _SHUT:
                continue  # clearing it is no use: they can't play then
            for t in free_v[:6]:
                chain = self._chain(v, s, t)
                if chain is None or any(u in (self.a[x], self.b[x]) for x in chain):
                    continue
                self._swap(chain, s, t)
                self.put(m, s)
                return True
        return False

    def _by_force(self, m: int, held: dict[tuple[int, int], int], step: int) -> list[int]:
        """Take a slot anyway, sending whoever had it back to wait."""
        best, least = [], 9.0
        for s in range(self.slots):
            there = {self.at[self.a[m]][s], self.at[self.b[m]][s]} - {_FREE}
            if _SHUT in there or there & set(self.pinned):
                continue
            price = len(there) + (4.0 if held.get((m, s), -1) > step else 0.0)
            if price < least:
                best, least = [s], price
            elif price == least:
                best.append(s)
        if not best:
            return [m]
        s = self.rng.choice(best)
        moved = sorted({self.at[self.a[m]][s], self.at[self.b[m]][s]} - {_FREE})
        for x in moved:
            self.lift(x)
            held[x, s] = step + 10 + self.rng.randrange(10)
        self.put(m, s)
        return moved

    def _chain(self, team: int, s: int, t: int) -> list[int] | None:
        """The matches in slots ``s`` and ``t`` linked to ``team``, which can trade slots together.

        None if somebody in it can't play in the other slot, or has a fixed match there.
        """
        chain: list[int] = []
        seen, queue = {team}, [team]
        while queue:
            row = self.at[queue.pop()]
            for x, other in ((row[s], row[t]), (row[t], row[s])):
                if x < 0:
                    continue
                if other == _SHUT or x in self.pinned:
                    return None
                if x not in chain:
                    chain.append(x)
                for y in (self.a[x], self.b[x]):
                    if y not in seen:
                        seen.add(y)
                        queue.append(y)
        return chain

    def _swap(self, chain: list[int], s: int, t: int) -> None:
        was = [(x, self.slot[x]) for x in chain]
        for x in chain:
            self.lift(x)
        for x, slot in was:
            self.put(x, t if slot == s else s)

    # ---- step three: closer to what was asked ---------------------------------------------

    def polish(self) -> None:
        """Trade slots while it helps, now and then accepting a worse trade to get past a dead end."""
        cost = self.cost()
        if cost <= 1e-9 or self.slots < 2:
            return
        best, kept = cost, list(self.slot)
        steps = min(4000, 40 * len(self.a))
        patience, since = max(500, 6 * len(self.a)), 0
        movable = [m for m in range(len(self.a)) if m not in self.pinned]
        if not movable:
            return
        for step in range(steps):
            heat = 2.0 * (1 - step / steps) ** 2
            since += 1
            if since > patience:
                break
            m = self.rng.choice(movable)
            s, t = self.slot[m], self.rng.randrange(self.slots)
            if s == t:
                continue
            chain = self._chain(self.a[m], s, t)
            if not chain:
                continue
            teams = {x for y in chain for x in (self.a[y], self.b[y])}
            before = self._local(chain, teams, s, t)
            self._swap(chain, s, t)
            change = self._local(chain, teams, s, t) - before
            if change > 0 and self.rng.random() >= 2.718 ** (-change / (heat + 1e-6)):
                self._swap(chain, t, s)
                continue
            cost += change
            if cost < best - 1e-9:
                best, kept, since = cost, list(self.slot), 0
                if best <= 1e-9:
                    break
        for m in movable:
            self.lift(m)
        for m in movable:
            self.put(m, kept[m])

    def _uneven(self, s: int) -> float:
        """A round with only a few matches costs more the further it is from a full one."""
        return 0.02 * (len(self.teams) // 2 - self.size[s]) ** 2

    def _local(self, chain: list[int], teams: set[int], s: int, t: int) -> float:
        return (
            sum(self.misplaced(m, self.slot[m]) + self.cost_of_pair(m) for m in chain)
            + sum(self.cost_of_team(x) for x in teams)
            + self._uneven(s)
            + self._uneven(t)
        )

    def cost(self) -> float:
        return (
            sum(self.misplaced(m, s) for m, s in enumerate(self.slot))
            + sum(self.cost_of_pair(ms[0]) for ms in self.of_pair.values())
            + sum(self.cost_of_team(x) for x in range(len(self.teams)))
            + sum(self._uneven(s) for s in range(self.slots))
        )

    def result(self) -> list[Placed]:
        out = []
        for m in sorted(range(len(self.a)), key=lambda m: (self.slot[m], self.a[m], self.b[m])):
            first, second = self.pinned.get(m, (self.teams[self.a[m]], self.teams[self.b[m]]))
            out.append(Placed(self.round_of[self.slot[m]], first, second, m in self.pinned))
        return out
