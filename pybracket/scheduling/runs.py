"""Breaking up runs of three at home or away that no choice of hosts alone can avoid.

Teams that meet twice must swap venues, and in a season of home and away divisions plus single
matches outside them, that can leave somebody three in a row whoever hosts what. The order of the
rounds is then the way out. Swapping two whole rounds never breaks a schedule, so this searches over
both together: which round comes when, and who hosts. It keeps every team's home and away totals.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace
from math import log
from typing import Any

from ..models.season import Calendar
from .rounds import Placed

__all__ = ["break_up_runs"]

_STEPS = 15000
_THREE = 10.0  # three in a row, against 0.3 for two
_IDLE = 3.0  # two rounds off running
_CLOSE = 20.0  # each round too few between two meetings
_SAME = 50.0  # hosting the same team twice running
_LONGEST = 4  # how many matches may change hosts together, round a loop of teams


def break_up_runs(
    placed: list[Placed], hosts: list[Any], calendar: Calendar, across: Sequence[bool], seed: int = 0
) -> tuple[list[Placed], list[Any]]:
    """The same matches with rounds and hosts traded until nobody has three in a row, or close to it.

    ``across`` says which matches are between divisions. Rounds only trade with others of their
    kind, so interleague rounds stay where the calendar put them. Rounds with a fixed match, or that
    somebody can't play, don't move at all.
    """
    if calendar.open or calendar.per_round > 1:
        return placed, hosts
    search = _Search(placed, hosts, calendar, across, random.Random(seed))
    if not search.threes():
        return placed, hosts
    where, home = search.run()
    out = [replace(p, round=r) for p, r in zip(placed, where, strict=True)]
    order = sorted(range(len(out)), key=lambda m: out[m].round)
    return [out[m] for m in order], [home[m] for m in order]


class _Search:
    def __init__(
        self,
        placed: list[Placed],
        hosts: list[Any],
        calendar: Calendar,
        across: Sequence[bool],
        rng: random.Random,
    ) -> None:
        self.rng = rng
        self.names = list(dict.fromkeys(t for p in placed for t in (p.first, p.second)))
        number = {t: i for i, t in enumerate(self.names)}
        self.teams = [(number[p.first], number[p.second]) for p in placed]
        self.host = [number[h] for h in hosts]
        self.where = [p.round for p in placed]
        last = max(self.where)
        self.inside: list[list[int]] = [[] for _ in range(last + 1)]
        # row[team][round] is True at home, False away, None with no match.
        self.row: list[list[bool | None]] = [[None] * (last + 1) for _ in self.names]
        for m, r in enumerate(self.where):
            self.inside[r].append(m)
            for t in self.teams[m]:
                self.row[t][r] = self.host[m] == t
        self.first = min(self.where)
        self.shut = {0, *range(self.first), *calendar.off_rounds}

        # What can move: rounds of one kind, and hosts nobody has fixed.
        stuck = {f[0] for f in calendar.fixed} | {r for _, away in calendar.unavailable for r in away}
        kinds: dict[frozenset[bool], list[int]] = {}
        for r, ms in enumerate(self.inside):
            if ms and r not in stuck:
                kinds.setdefault(frozenset(across[m] for m in ms), []).append(r)
        self.kinds = [rounds for rounds in kinds.values() if len(rounds) > 1]
        pairs: dict[frozenset[int], list[int]] = {}
        for m, pair in enumerate(self.teams):
            pairs.setdefault(frozenset(pair), []).append(m)
        self.again = [ms for ms in pairs.values() if len(ms) > 1]
        free = [ms for ms in pairs.values() if not any(placed[m].pinned for m in ms)]
        self.even = [ms for ms in free if len(ms) % 2 == 0]
        self.once: dict[int, list[tuple[int, int]]] = {}
        for ms in free:
            if len(ms) == 1:
                a, b = self.teams[ms[0]]
                self.once.setdefault(a, []).append((b, ms[0]))
                self.once.setdefault(b, []).append((a, ms[0]))
        self.starts = list(self.once)
        # Meetings stay as far apart as they are now, up to a quarter of the season.
        now = min((y - x for ms in self.again for x, y in self._apart(ms)), default=1)
        self.gap = max(min(now, last // 4), calendar.rematch_gap or 1)

    # ---- what it costs --------------------------------------------------------------------

    def _of_team(self, t: int) -> float:
        row = self.row[t]
        played = [h for h in row if h is not None]
        threes = sum(a == b == c for a, b, c in zip(played, played[1:], played[2:], strict=False))
        twos = sum(a == b for a, b in zip(played, played[1:], strict=False))
        off = [r for r, h in enumerate(row) if h is None and r not in self.shut]
        idle = sum(b == a + 1 for a, b in zip(off, off[1:], strict=False))
        return _THREE * threes + 0.3 * twos + _IDLE * idle

    def _apart(self, ms: list[int]) -> list[tuple[int, int]]:
        rounds = sorted(self.where[m] for m in ms)
        return list(zip(rounds, rounds[1:], strict=False))

    def _of_rematches(self) -> float:
        cost = 0.0
        for ms in self.again:
            order = sorted(ms, key=self.where.__getitem__)
            for x, y in zip(order, order[1:], strict=False):
                cost += _CLOSE * max(0, self.gap - (self.where[y] - self.where[x]))
                cost += _SAME * (self.host[x] == self.host[y])
        return cost

    def threes(self) -> bool:
        return any(self._run(t) for t in range(len(self.names)))

    def _run(self, t: int) -> bool:
        played = [h for h in self.row[t] if h is not None]
        return any(a == b == c for a, b, c in zip(played, played[1:], played[2:], strict=False))

    # ---- what can change ------------------------------------------------------------------

    def _trade(self, r: int, s: int) -> None:
        for row in self.row:
            row[r], row[s] = row[s], row[r]
        self.inside[r], self.inside[s] = self.inside[s], self.inside[r]
        for now in (r, s):
            for m in self.inside[now]:
                self.where[m] = now

    def _flip(self, ms: Sequence[int]) -> None:
        for m in ms:
            a, b = self.teams[m]
            self.host[m] = a + b - self.host[m]
            for t in (a, b):
                self.row[t][self.where[m]] = self.host[m] == t

    def _loop(self) -> list[int]:
        """Matches where A hosts B, B hosts C and C hosts A. Turned round, nobody's totals change."""
        start = team = self.rng.choice(self.starts)
        path: list[int] = []
        while len(path) < _LONGEST:
            hosting = [(o, m) for o, m in self.once[team] if self.host[m] == team and m not in path]
            closing = [m for other, m in hosting if other == start]
            if closing:
                return [*path, closing[0]]
            if not hosting:
                break
            team, m = self.rng.choice(hosting)
            path.append(m)
        return []

    # ---- the search -----------------------------------------------------------------------

    def run(self) -> tuple[list[int], list[Any]]:
        rng = self.rng
        each = [self._of_team(t) for t in range(len(self.names))]
        rematches = self._of_rematches()
        now = least = sum(each) + rematches
        best = list(self.where), list(self.host)
        for step in range(_STEPS):
            allowed = -3.0 * (1 - step / _STEPS) ** 2 * log(rng.random() or 1e-12)
            if self.kinds and rng.random() < 0.1:
                r, s = rng.sample(rng.choice(self.kinds), 2)
                self._trade(r, s)
                fresh = [self._of_team(t) for t in range(len(self.names))]
                apart = self._of_rematches()
                total = sum(fresh) + apart
                if total - now >= allowed:
                    self._trade(r, s)
                    continue
                each, rematches, now = fresh, apart, total
            else:
                if self.even and (not self.starts or rng.random() < 0.35):
                    ms = rng.choice(self.even)
                else:
                    ms = self._loop() if self.starts else []
                if not ms:
                    continue
                self._flip(ms)
                changed = {t: self._of_team(t) for t in sorted({t for m in ms for t in self.teams[m]})}
                change = sum(cost - each[t] for t, cost in changed.items())
                if change >= allowed:
                    self._flip(ms)
                    continue
                now += change
                for t, cost in changed.items():
                    each[t] = cost
            if now < least - 1e-9:
                least, best = now, (list(self.where), list(self.host))
                if not rematches and not any(cost >= _THREE and self._run(t)
                                             for t, cost in enumerate(each)):
                    break
        where, host = best
        return where, [self.names[h] for h in host]
