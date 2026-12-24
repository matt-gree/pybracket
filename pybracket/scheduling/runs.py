"""Getting rid of three in a row at home or away.

Every step starts from a run of three that is there now and changes who hosts one of its matches.
Nobody's home and away totals may change, nor how evenly two teams share their meetings, so a match
is hardly ever turned round alone. It goes with another meeting of the same two teams, or with a loop
of matches (A hosts B, B hosts C, C hosts A). Working from the runs themselves is what makes this
quick: a change somewhere at random hardly ever helps.

Some orders of play can't be hosted without a run of three, whoever hosts what. Then matches trade
rounds. Two rounds are taken, and everything linked to one match in either changes places: its two
teams' matches in the other round, their opponents' matches, and so on until the chain ends. Nobody
is then in two places at once, and the search goes on from there.

A team's season is kept as the bits of one number, 1 for each match at home, in the order played.
That makes counting its runs three machine operations, and trying a change nearly free.
"""

from __future__ import annotations

import random
from collections.abc import Collection, Iterable, Sequence
from dataclasses import replace
from math import exp
from typing import Any

from ..models.season import Calendar
from .rounds import Placed

__all__ = ["break_up_runs", "trade_rounds"]

_PATIENCE = 4000  # steps without getting anywhere before giving up
_TRADES = 400  # trades of rounds without getting anywhere before giving up
_AFTER_TRADE = 60  # the patience after each trade
_WARMTH = 0.35  # how readily a step that makes things worse is taken
_AGAIN = 0.3  # hosting the same team twice running, against 1 for a run of three
_RESTED = 6  # steps before a match changes again, if anything else will do

Change = tuple[int, ...]  # matches that change hosts together


def break_up_runs(
    matches: Sequence[tuple[Any, Any, int]], hosts: list[Any], hosted: Collection[int], seed: int = 0
) -> list[Any]:
    """``hosts`` changed until nobody has three in a row, or as few as can be found.

    ``matches`` are ``(first, second, round)`` in the order played. The hosts of ``hosted`` stay.
    """
    search = _Search(matches, hosts, hosted, random.Random(seed))
    search.level()
    search.settle(_PATIENCE)
    return search.hosts


def trade_rounds(
    placed: list[Placed], hosts: list[Any], calendar: Calendar, across: Sequence[bool], seed: int = 0
) -> tuple[list[Placed], list[Any]]:
    """The same matches with rounds traded as well, for an order of play that no hosts would suit.

    ``across`` says which matches are between divisions. Matches only trade between rounds of one
    kind, so interleague rounds stay where the calendar put them. A fixed match doesn't move, nobody
    is moved to a round they can't play, and no trade brings return matches or rounds off closer
    together than they were or than a sixth of the season.
    """
    if calendar.open or calendar.per_round > 1:
        return placed, hosts
    rng = random.Random(seed)
    pinned = {i for i, p in enumerate(placed) if p.pinned}
    search = _Search([(p.first, p.second, p.round) for p in placed], hosts, pinned, rng)
    if not search.total:
        return placed, hosts
    away = {(t, r) for t, rounds in calendar.unavailable for r in rounds}
    kind: dict[int, set[bool]] = {}
    for p, x in zip(placed, across, strict=True):
        kind.setdefault(p.round, set()).add(x)
    partners = {r: [s for s in kind if s != r and kind[s] == kind[r]] for r in kind}
    playing = [r for r in range(min(kind), max(kind) + 1) if r not in calendar.off_rounds]
    gap = max(min(search.closest(), max(kind) // 6), calendar.rematch_gap or 1)
    now, least, best, since = search.total, search.total, search.state(), 0
    while least and since < _TRADES:
        since += 1
        m = rng.choice(search.some_run())
        r = search.round_of[m]
        if not partners[r]:
            continue
        s = rng.choice(partners[r])
        chain = search.chain(m, r, s)
        teams = {t for x in chain for t in search.teams[x]}
        if pinned.intersection(chain) or any((t, r) in away or (t, s) in away for t in teams):
            continue
        before = search.state()
        crowded = search.crowding(chain, teams, gap, playing)
        search.trade(chain, teams, r, s)
        if search.crowding(chain, teams, gap, playing) > crowded:
            search.trade(chain, teams, r, s)
            continue
        search.settle(_AFTER_TRADE)
        if search.total > now + (rng.random() < 0.1):
            search.restore(before)
            continue
        now = search.total
        if now < least:
            least, best, since = now, search.state(), 0
    rounds, home = best
    order = sorted(range(len(placed)), key=rounds.__getitem__)
    return [replace(placed[m], round=rounds[m]) for m in order], [home[m] for m in order]


def _runs(row: int, whole: int) -> int:
    """Which three matches in a row have one venue, as bits. ``whole`` has a 1 for every match."""
    away = row ^ whole
    return (row & row >> 1 & row >> 2) | (away & away >> 1 & away >> 2)


def _repeats(hosts: list[bool]) -> int:
    return sum(x == y for x, y in zip(hosts, hosts[1:], strict=False))


class _Search:
    """Who hosts each match and when it is played, with every run of three there is."""

    def __init__(
        self,
        matches: Sequence[tuple[Any, Any, int]],
        hosts: list[Any],
        hosted: Collection[int],
        rng: random.Random,
    ) -> None:
        self.rng = rng
        self.teams = [(a, b) for a, b, _ in matches]
        self.free = [m not in hosted for m in range(len(matches))]
        self.of_team: dict[Any, list[int]] = {}
        meetings: dict[frozenset[Any], list[int]] = {}
        for m, (a, b) in enumerate(self.teams):
            self.of_team.setdefault(a, []).append(m)
            self.of_team.setdefault(b, []).append(m)
            meetings.setdefault(frozenset((a, b)), []).append(m)
        self.meetings = list(meetings.values())
        self.same = {m: ms for ms in self.meetings for m in ms}
        self.whole = {t: (1 << len(ms)) - 1 for t, ms in self.of_team.items()}
        self.restore(([r for *_, r in matches], hosts))

    def state(self) -> tuple[list[int], list[Any]]:
        return list(self.round_of), list(self.hosts)

    def restore(self, state: tuple[list[int], list[Any]]) -> None:
        self.round_of, self.hosts = list(state[0]), list(state[1])
        self.lead: dict[Any, dict[Any, list[int]]] = {t: {} for t in self.of_team}
        for ms in self.meetings:
            self._recount(ms)
        self.ahead = {
            t: 2 * sum(self.hosts[m] == t for m in ms) - len(ms) for t, ms in self.of_team.items()
        }
        self.order: dict[Any, list[int]] = {}
        self.bit: dict[Any, dict[int, int]] = {}  # where each match is in a team's season
        self.home: dict[Any, int] = {}
        self.count: dict[Any, int] = {}  # runs of three
        self.total = 0
        self.line_up(self.of_team)

    def line_up(self, teams: Iterable[Any]) -> None:
        """Put these teams' matches in the order played."""
        for t in teams:
            order = sorted(self.of_team[t], key=self.round_of.__getitem__)
            self.order[t] = order
            self.bit[t] = {m: 1 << i for i, m in enumerate(order)}
            self.home[t] = sum(1 << i for i, m in enumerate(order) if self.hosts[m] == t)
            self._tally(t)

    def _tally(self, t: Any) -> None:
        count = _runs(self.home[t], self.whole[t]).bit_count()
        self.total += count - self.count.get(t, 0)
        self.count[t] = count

    def some_run(self) -> list[int]:
        """The three matches of a run, drawn from all there are."""
        at = self.rng.randrange(self.total)
        teams = iter(self.count)
        t = next(teams)
        while at >= self.count[t]:
            at -= self.count[t]
            t = next(teams)
        runs = _runs(self.home[t], self.whole[t])
        for _ in range(at):
            runs &= runs - 1  # drop the lowest
        first = (runs & -runs).bit_length() - 1
        return self.order[t][first : first + 3]

    # ---- rounds ---------------------------------------------------------------------------

    def chain(self, m: int, r: int, s: int) -> list[int]:
        """The matches of two rounds that have to change places with ``m``."""
        out, seen = [m], {m}
        for x in out:
            for t in self.teams[x]:
                for o in self.of_team[t]:
                    if self.round_of[o] in (r, s) and o not in seen:
                        seen.add(o)
                        out.append(o)
        return out

    def trade(self, chain: list[int], teams: Iterable[Any], r: int, s: int) -> None:
        for m in chain:
            self.round_of[m] = s if self.round_of[m] == r else r
        self.line_up(teams)

    def _apart(self, ms: list[int]) -> list[int]:
        rounds = sorted(self.round_of[m] for m in ms)
        return [y - x for x, y in zip(rounds, rounds[1:], strict=False)]

    def closest(self) -> int:
        """The fewest rounds between two meetings of the same teams."""
        return min((d for ms in self.meetings for d in self._apart(ms)), default=1)

    def crowding(
        self, chain: list[int], teams: Iterable[Any], gap: int, playing: list[int]
    ) -> int:
        """Rounds short of ``gap`` between meetings, and times a team is off two rounds running."""
        again = {id(self.same[m]): self.same[m] for m in chain if len(self.same[m]) > 1}
        short = sum(max(0, gap - d) for ms in again.values() for d in self._apart(ms))
        for t in teams:
            if len(self.of_team[t]) < len(playing):
                busy = {self.round_of[m] for m in self.of_team[t]}
                off = [x not in busy for x in playing]
                short += sum(a and b for a, b in zip(off, off[1:], strict=False))
        return short

    # ---- changing hosts -------------------------------------------------------------------

    def _change(self, change: Change) -> None:
        """Turn matches round and bring every count up to date."""
        for m in change:
            a, b = self.teams[m]
            host, visitor = (b, a) if self.hosts[m] == a else (a, b)
            self.hosts[m] = host
            self.ahead[host] += 2
            self.ahead[visitor] -= 2
            self.home[a] ^= self.bit[a][m]
            self.home[b] ^= self.bit[b][m]
        for m in change:
            self._recount(self.same[m])
        for t in {t for m in change for t in self.teams[m]}:
            self._tally(t)

    def _recount(self, ms: list[int]) -> None:
        """Who hosts the odd meeting of two teams, and which matches could go the other way."""
        a, b = self.teams[ms[0]]
        self.lead[a].pop(b, None)
        self.lead[b].pop(a, None)
        if len(ms) % 2 == 0:
            return
        ahead = 2 * sum(self.hosts[m] == a for m in ms) - len(ms)
        if abs(ahead) == 1:
            x, y = (a, b) if ahead > 0 else (b, a)
            able = [m for m in ms if self.free[m] and self.hosts[m] == x]
            if able:
                self.lead[x][y] = able

    def level(self) -> None:
        """Bring every team's home and away matches within one of each other.

        This always succeeds where no host is fixed. Count only the odd meeting of each two teams,
        the rest being shared. From a team with too many at home, follow who hosts whom as far as it
        goes: those teams host nobody outside the group, so on average they aren't ahead, and one of
        them must be behind. Turning round the matches on the way there helps both ends and leaves
        everyone between as they were. The same goes backwards from a team with too few.
        """
        stuck: set[Any] = set()
        while off := [t for t, n in self.ahead.items() if abs(n) > 1 and t not in stuck]:
            start = max(off, key=lambda t: abs(self.ahead[t]))
            change = self._way_out(start, 1 if self.ahead[start] > 0 else -1)
            if change:
                self._change(change)
                stuck.clear()
            else:
                stuck.add(start)

    def _way_out(self, start: Any, sign: int) -> Change:
        came: dict[Any, tuple[Any, int]] = {}
        queue = [start]
        for t in queue:
            if sign > 0:
                steps = [(o, ms[0]) for o, ms in self.lead[t].items()]
            else:
                steps = [(o, self.lead[o][t][0]) for o in self.lead if t in self.lead[o]]
            for other, m in steps:
                if other == start or other in came:
                    continue
                came[other] = (t, m)
                if sign * (self.ahead[start] - self.ahead[other]) > 2:
                    change = []
                    while other != start:
                        other, m = came[other]
                        change.append(m)
                    return tuple(change)
                queue.append(other)
        return ()

    def _options(self, m: int) -> list[Change]:
        """Ways to turn ``m`` round that leave every total as it was."""
        if not self.free[m]:
            return []
        a, b = self.teams[m]
        x, y = (a, b) if self.hosts[m] == a else (b, a)
        out: list[Change] = [(m, o) for o in self.same[m] if self.hosts[o] == y and self.free[o]]
        lead = self.lead
        if y not in lead[x]:
            return out
        if self.ahead[x] == 1 and self.ahead[y] == -1:
            out.append((m,))  # each has an odd match, which can go either way
        pick = self.rng.choice
        nexts = list(lead[y])
        self.rng.shuffle(nexts)
        found = 0
        for z in nexts:
            on = lead[z]
            if x in on:
                out.append((m, pick(lead[y][z]), pick(on[x])))
                found += 1
            elif on:
                w = pick(list(on))
                if w != y and x in lead[w]:
                    out.append((m, pick(lead[y][z]), pick(on[w]), pick(lead[w][x])))
                    found += 1
            if found == 4:
                break
        return out

    def _worse(self, change: Change) -> float:
        """What a change would add in runs, and in teams visiting the same place twice running."""
        rows: dict[Any, int] = {}
        for m in change:
            for t in self.teams[m]:
                rows[t] = rows.get(t, self.home[t]) ^ self.bit[t][m]
        cost = 0.0
        for t, row in rows.items():
            cost += _runs(row, self.whole[t]).bit_count() - self.count[t]
        for ms in {id(self.same[m]): self.same[m] for m in change}.values():
            if len(ms) > 2:
                first = self.teams[ms[0]][0]
                order = sorted(ms, key=self.round_of.__getitem__)
                now = [self.hosts[m] == first for m in order]
                new = [h ^ (m in change) for h, m in zip(now, order, strict=True)]
                cost += _AGAIN * (_repeats(new) - _repeats(now))
        return cost

    def settle(self, patience: int) -> None:
        """Change hosts, a run at a time, until none is left or ``patience`` steps bring nothing."""
        rng = self.rng
        least, best = self.total, list(self.hosts)
        rested: dict[int, int] = {}
        step = last = 0
        while self.total and step - last < patience:
            step += 1
            pick: tuple[float, float, Change] | None = None
            for m in self.some_run():
                late = 3.0 * (rested.get(m, 0) > step)
                for change in self._options(m):
                    choice = (self._worse(change) + late, rng.random(), change)
                    if pick is None or choice < pick:
                        pick = choice
            if pick is None or (pick[0] > 0 and rng.random() > exp(-pick[0] / _WARMTH)):
                continue
            self._change(pick[2])
            rested.update((m, step + _RESTED) for m in pick[2])
            if self.total < least:
                least, best, last = self.total, list(self.hosts), step
        if self.total > least:
            self.restore((self.round_of, best))
