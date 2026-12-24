"""Who plays whom in a season: every meeting, before any of them has a round or a venue."""

from __future__ import annotations

import random
from collections import Counter, deque
from collections.abc import Callable
from typing import Any

from ..errors import ValidationError
from ..models.season import Matchups, Pick

__all__ = ["season_matchups", "strength_places", "Meeting"]

Meeting = tuple[int, int]  # two team numbers, the smaller first
_LOOKS = 6000  # how many chains of swaps to try for a better draw
_SPREAD = 4  # what a second opponent from one division costs, against being one place further apart


def strength_places(rosters: list[list[Any]], levels: list[int]) -> dict[Any, int]:
    """Each team's place in order of strength, from 0.

    Divisions on the same level are equals, so each one's best team is level with the others'. A
    lower level starts where the longest division above it ends.
    """
    starts: dict[int, int] = {}
    at = 0
    for level in sorted(set(levels)):
        starts[level] = at
        at += max(len(r) for r, own in zip(rosters, levels, strict=True) if own == level)
    return {
        pid: starts[level] + i
        for roster, level in zip(rosters, levels, strict=True)
        for i, pid in enumerate(roster)
    }


def season_matchups(
    rosters: list[list[Any]],
    conference_of: list[int],
    rules: Matchups,
    must_meet: list[tuple[Any, Any]],
    *,
    levels: list[int] | None = None,
    by_round: bool = False,
) -> Counter[tuple[Any, Any]]:
    """How often each pair meets, as ``{(a, b): times}`` with each pair listed one way round.

    ``rosters`` are the divisions, best team first, and ``conference_of`` gives each division's
    conference. ``must_meet`` are pairs with a match fixed in the calendar, so they need one.
    ``levels`` puts divisions above one another, 0 being the top. Left out, they are all equals.

    Some draws take a round longer than they need: three teams who all play each other can't do it
    in two. ``by_round`` draws one opponent for everybody at a time, each of which is a round.
    """
    book = _Book(rosters, conference_of, rules, must_meet, levels or [0] * len(rosters), by_round)
    if rules.matches is not None and _overfull(book, rules):
        # A round robin alone is longer than the season, so play part of one.
        most = [
            max(0, min(rules.matches - extra, book.size[d] - 1))
            for d, extra in zip(book.div, book.extra(), strict=True)
        ]
        book.pick("division", Pick(rules.matches, by="even"), most)
    else:
        named = [(name, getattr(rules, name)) for name in ("division", "conference", "others")]
        for scope, rule in [*named, *(((a, b), rule) for a, b, rule in rules.between)]:
            if isinstance(rule, Pick):
                book.pick(scope, rule, book.quota(scope, rule))
            elif rule:
                book.all_of(scope, rule)
    book.add_promised()
    if rules.matches is not None:
        book.fill_to(rules.matches)
    ids = [pid for roster in rosters for pid in roster]
    return Counter({(ids[a], ids[b]): n for (a, b), n in sorted(book.times.items()) if n})


def _overfull(book: _Book, rules: Matchups) -> bool:
    if rules.conference or rules.others or rules.between or isinstance(rules.division, Pick):
        return False
    assert rules.matches is not None
    most = max(book.size[d] - 1 + extra for d, extra in zip(book.div, book.extra(), strict=True))
    return rules.division == 1 and most > rules.matches


class _Book:
    """The season's meetings as they are decided, with teams numbered in roster order."""

    def __init__(
        self,
        rosters: list[list[Any]],
        conference_of: list[int],
        rules: Matchups,
        must_meet: list[tuple[Any, Any]],
        levels: list[int],
        by_round: bool,
    ) -> None:
        self.by_round, self.rules = by_round, rules
        number = {pid: i for i, pid in enumerate(pid for r in rosters for pid in r)}
        self.names = list(number)
        self.n = len(number)
        self.size = [len(r) for r in rosters]
        self.div = [d for d, r in enumerate(rosters) for _ in r]
        self.rank = [i for r in rosters for i in range(len(r))]
        self.conf = [conference_of[d] for d in self.div]
        # Strength is the order of finish across the whole league.
        self.place = list(strength_places(rosters, levels).values())
        if strange := [d for a, b, _ in rules.between for d in (a, b) if not 0 <= d < len(rosters)]:
            raise ValidationError(
                f"Matchups.between names division {strange[0]}, but they go from 0 to "
                f"{len(rosters) - 1}."
            )
        self.rng = random.Random(rules.seed)
        self.times: Counter[Meeting] = Counter()

        def pairs(listed: Any, what: str) -> list[Meeting]:
            out = []
            for a, b in listed:
                if a not in number or b not in number:
                    raise ValidationError(f"{what} names {a if a not in number else b!r}, who isn't here.")
                out.append(_pair(number[a], number[b]))
            return out

        self.never = set(pairs(rules.never, "never"))
        self.promised = Counter(pairs(must_meet, "fixed"))
        for pair in pairs(rules.always, "always"):
            self.promised[pair] = max(1, self.promised[pair])
        self.exact: dict[Meeting, int] = {}
        for a, b, times in rules.exactly:
            [pair] = pairs([(a, b)], "exactly")
            self.exact[pair] = times
            if self.promised[pair] > times:
                raise ValidationError(
                    f"{a!r} and {b!r} have {self.promised[pair]} fixed matches, more than the "
                    f"{times} they are to play."
                )
            if times:
                self.promised[pair] = times
            else:
                self.never.add(pair)
        self.promised = +self.promised
        if clash := self.never & set(self.promised):
            a, b = min(clash)
            raise ValidationError(
                f"{self.names[a]!r} and {self.names[b]!r} have a fixed match but may never meet."
            )

    # ---- the rules ------------------------------------------------------------------------

    def scope(self, a: int, b: int) -> Any:
        """Which of the rules decides whether these two meet."""
        return self.rules.rule_for(self.div[a], self.div[b], self.conf[a] == self.conf[b])[0]

    def extra(self) -> list[int]:
        """Each team's matches from ``exactly``, past the one a round robin has against a rival."""
        out = [0] * self.n
        for (a, b), times in self.exact.items():
            for t in (a, b):
                out[t] += times - 1 if times and self.div[a] == self.div[b] else times
        return out

    def quota(self, scope: Any, rule: Pick) -> list[int]:
        """How many opponents a ``Pick`` gives each team."""
        if isinstance(scope, str):
            if not self.rules.between:
                return [rule.count] * self.n
            # Teams whose every opponent of this kind has a rule in ``between`` have none to pick.
            has = {t for pair in self.group(scope) for t in pair}
            return [rule.count if t in has else 0 for t in range(self.n)]
        first, second = scope
        if first == second:
            return [rule.count if d == first else 0 for d in self.div]
        if rule.by == "tiers" and self.size[first] != self.size[second]:
            raise ValidationError("Picking by tiers needs two divisions of the same size.")
        each, spare = divmod(rule.count * self.size[first], self.size[second])
        # Any left over go to those nearest in strength to the division they come from.
        ours = [self.place[t] for t in range(self.n) if self.div[t] == first]
        theirs = [t for t in range(self.n) if self.div[t] == second]
        theirs.sort(key=lambda t: (min(abs(self.place[t] - p) for p in ours), self.rank[t]))
        out = [rule.count if d == first else 0 for d in self.div]
        for i, t in enumerate(theirs):
            out[t] = each + (i < spare)
        return out

    def group(self, scope: Any) -> list[Meeting]:
        return [
            (a, b)
            for a in range(self.n)
            for b in range(a + 1, self.n)
            if self.scope(a, b) == scope and (a, b) not in self.never
        ]

    def all_of(self, scope: Any, times: int) -> None:
        for pair in self.group(scope):
            self.times[pair] += times

    def pick(self, scope: Any, rule: Pick, need: list[int]) -> None:
        group = [
            (a, b)
            for a, b in self.group(scope)
            if rule.within is None or abs(self.place[a] - self.place[b]) <= rule.within
        ]
        wanted = [p for p in group if p in self.promised]
        chosen: list[Meeting] = []
        if rule.by == "tiers":
            assert rule.tiers is not None
            each = rule.count // rule.tiers
            tier = [r * rule.tiers // self.size[d] for r, d in zip(self.rank, self.div, strict=True)]
            for i in range(rule.tiers):
                for j in range(i, rule.tiers):
                    part = [(a, b) for a, b in group if {tier[a], tier[b]} == {i, j}]
                    quota = [each if need[t] and tier[t] in (i, j) else 0 for t in range(self.n)]
                    chosen += self.choose(part, quota, "even", scope, rule, wanted)
        else:
            chosen = self.choose(group, need, rule.by, scope, rule, wanted)
        for pair in chosen:
            self.times[pair] += rule.times

    def add_promised(self) -> None:
        for pair, times in self.promised.items():
            self.times[pair] = max(self.times[pair], times)
        for pair, times in self.exact.items():
            self.times[pair] = times

    def fill_to(self, matches: int) -> None:
        """Add matches until everyone plays ``matches``, against the opponents they've met least."""
        by = "closest" if len(self.size) > 1 else "even"
        for _ in range(matches):
            degree = self.degree()
            need = [matches - d for d in degree]
            if min(need) < 0:
                worst = need.index(min(need))
                raise ValidationError(
                    f"{self.names[worst]!r} already has {degree[worst]} matches under the other "
                    f"rules, more than matches={matches}. Raise it, or play fewer meetings."
                )
            if sum(need) <= 1:
                return
            open_pairs = [
                (a, b)
                for a in range(self.n)
                for b in range(a + 1, self.n)
                if need[a] and need[b] and (a, b) not in self.never and (a, b) not in self.exact
            ]
            if not open_pairs:
                break
            # Those who haven't met go first, outside the division before inside it.
            def turn(pair: Meeting) -> tuple[int, bool]:
                return self.times[pair], self.div[pair[0]] == self.div[pair[1]]

            first = min(map(turn, open_pairs))
            level = [p for p in open_pairs if turn(p) == first]
            added = self.subgraph(level, need, by, [])
            if not added:
                break
            for pair in added:
                self.times[pair] += 1
        short = {t: matches - d for t, d in enumerate(self.degree()) if d < matches}
        if any(v > 1 for v in short.values()) or len(short) > max(self.size):
            raise ValidationError(self._cannot(short, f"matches={matches}"))

    def degree(self) -> list[int]:
        out = [0] * self.n
        for (a, b), times in self.times.items():
            out[a] += times
            out[b] += times
        return out

    # ---- choosing opponents ---------------------------------------------------------------

    def choose(
        self,
        group: list[Meeting],
        need: list[int],
        by: str,
        scope: Any,
        rule: Pick,
        wanted: list[Meeting],
    ) -> list[Meeting]:
        """``need`` opponents each from ``group``. At most one short, where the numbers don't divide."""
        out = self.subgraph(group, need, by, [p for p in wanted if p in group])
        got = Counter(t for pair in out for t in pair)
        short = {t: need[t] - got[t] for t in range(self.n) if got[t] < need[t]}
        if any(v > 1 for v in short.values()):
            where = scope if isinstance(scope, str) else f"between {scope}"
            raise ValidationError(self._cannot(short, f"{where}=Pick({rule.count}, by={rule.by!r})"))
        return out

    def _cannot(self, short: dict[int, int], what: str) -> str:
        worst = max(short, key=lambda t: short[t])
        return (
            f"{what} can't be done: {self.names[worst]!r} would be {short[worst]} matches short, "
            "because there aren't enough opponents left for everyone. Ask for fewer, or widen who "
            "they can play."
        )

    def costs(self, by: str, group: list[Meeting]) -> Callable[[Meeting], float]:
        if by == "random":
            drawn = {pair: self.rng.random() for pair in group}
            return lambda pair: drawn[pair]
        if by == "closest":
            return lambda pair: float((self.place[pair[0]] - self.place[pair[1]]) ** 2)
        if by == "apart":
            last = max(self.place)
            return lambda pair: float((self.place[pair[0]] + self.place[pair[1]] - last) ** 2)
        return lambda pair: 0.0

    def subgraph(
        self,
        group: list[Meeting],
        need: list[int],
        by: str,
        wanted: list[Meeting],
    ) -> list[Meeting]:
        """The cheapest meetings that give everyone ``need`` opponents, found by improving swaps."""
        if self.by_round and max(need) > 1 and not wanted:
            drawn: list[Meeting] = []
            left = list(need)
            while max(left) > 0:
                turn = [int(v > 0) for v in left]
                part = self.subgraph([p for p in group if p not in drawn], turn, by, [])
                if not part:
                    break
                drawn += part
                for a, b in part:
                    left[a] -= 1
                    left[b] -= 1
            if max(left) <= 0 or sum(left) <= 1:
                return sorted(drawn)
        cost = self.costs(by, group)
        chosen = set(wanted)
        left = list(need)
        for a, b in wanted:
            left[a] -= 1
            left[b] -= 1
        drift = _Drift(self, need, cost)
        for pair in chosen:
            drift.add(pair, 1)
        near: list[list[int]] = [[] for _ in range(self.n)]
        for a, b in group:
            near[a].append(b)
            near[b].append(a)
        order = sorted(
            group,
            key=lambda p: (cost(p), self.place[p[0]] + self.place[p[1]], self.place[p[0]], p),
        )
        # Cheapest first, but someone's second opponent from one division waits for the others.
        for extra in range(len(self.size) * max(need, default=0) + 1):
            for pair in order:
                a, b = pair
                if pair in chosen or left[a] <= 0 or left[b] <= 0:
                    continue
                if drift.crowding(pair) > extra:
                    continue
                chosen.add(pair)
                drift.add(pair, 1)
                left[a] -= 1
                left[b] -= 1
            if not any(v > 0 for v in left):
                break
        keep = set(wanted)
        self._complete(chosen, left, near, drift, keep)
        if by == "random":
            return sorted(chosen)  # any improvement would make it less of a draw
        _improve(chosen, set(group), keep, drift)
        looked = [0]
        while by != "even" and _rotate(chosen, near, keep, drift, looked):
            _improve(chosen, set(group), keep, drift)
        return sorted(chosen)

    def _complete(
        self,
        chosen: set[Meeting],
        left: list[int],
        near: list[list[int]],
        drift: _Drift,
        keep: set[Meeting],
    ) -> None:
        """Give the teams still short an opponent by rearranging others' (an alternating path).

        The path ends at another short team, or, for a team short of two or more, by passing one of
        them on to a team short of fewer, so that a shortage nobody can avoid is shared out.
        """
        stuck: set[int] = set()
        while True:
            start = next((t for t in range(self.n) if left[t] > 0 and t not in stuck), None)
            if start is None:
                return
            tries = (_path(start, chosen, left, near, self.rng, keep) for _ in range(40))
            path = next(filter(None, tries), None)
            if path is None:
                stuck.add(start)
                continue
            for i, (u, v) in enumerate(zip(path, path[1:], strict=False)):
                pair = _pair(u, v)
                if i % 2 == 0:
                    chosen.add(pair)
                    drift.add(pair, 1)
                else:
                    chosen.remove(pair)
                    drift.add(pair, -1)
            left[path[0]] -= 1
            left[path[-1]] += 1 if len(path) % 2 else -1
            stuck.clear()


class _Drift:
    """What the chosen meetings cost: each one's own cost, crowded divisions, uneven opposition."""

    def __init__(self, book: _Book, need: list[int], cost: Callable[[Meeting], float]) -> None:
        self.book, self.cost = book, cost
        self.per_div = [[0] * len(book.size) for _ in range(book.n)]
        self.faced = [0.0] * book.n
        middle = sum(book.place) / book.n
        self.lean = [place - middle for place in book.place]
        for (a, b), times in book.times.items():
            self.faced[a] += times * self.lean[b]
            self.faced[b] += times * self.lean[a]

    def crowding(self, pair: Meeting) -> int:
        a, b = pair
        div = self.book.div
        return max(self.per_div[a][div[b]], self.per_div[b][div[a]]) if div[a] != div[b] else 0

    def add(self, pair: Meeting, sign: int) -> None:
        a, b = pair
        div = self.book.div
        self.per_div[a][div[b]] += sign
        self.per_div[b][div[a]] += sign
        self.faced[a] += sign * self.lean[b]
        self.faced[b] += sign * self.lean[a]

    def of(self, teams: tuple[int, ...]) -> float:
        total = 0.0
        for t in teams:
            own = self.book.div[t]
            total += _SPREAD / 2 * sum(k * k for d, k in enumerate(self.per_div[t]) if d != own)
            total += 0.01 * self.faced[t] ** 2
        return total


    def change(self, team: int, old: int, new: int) -> float:
        """What :meth:`of` would gain or lose for ``team`` meeting ``new`` in place of ``old``."""
        faced, per_div, div = self.faced[team], self.per_div[team], self.book.div
        shift = self.lean[new] - self.lean[old]
        out = 0.01 * shift * (2 * faced + shift)
        if div[old] != div[new]:
            if div[old] != div[team]:
                out += _SPREAD / 2 * (1 - 2 * per_div[div[old]])
            if div[new] != div[team]:
                out += _SPREAD / 2 * (1 + 2 * per_div[div[new]])
        return out


def _improve(chosen: set[Meeting], group: set[Meeting], keep: set[Meeting], drift: _Drift) -> None:
    """Swap opponents between two meetings for as long as that makes the whole draw better."""
    cost = drift.cost
    for _ in range(60):
        better = False
        pairs = sorted(chosen - keep)
        for i, first in enumerate(pairs):
            if first not in chosen:
                continue
            a, b = first
            for second in pairs[i + 1 :]:
                c, d = second
                if a in second or b in second or second not in chosen:
                    continue
                for x, y in ((c, d), (d, c)):  # a meets x, and b meets y
                    new = (_pair(a, x), _pair(b, y))
                    if new[0] in chosen or new[1] in chosen or not group.issuperset(new):
                        continue
                    change = cost(new[0]) + cost(new[1]) - cost(first) - cost(second)
                    change += drift.change(a, b, x) + drift.change(b, a, y)
                    change += drift.change(x, y, a) + drift.change(y, x, b)
                    if change < -1e-9:
                        chosen -= {first, second}
                        chosen |= set(new)
                        for pair, sign in ((first, -1), (second, -1), (new[0], 1), (new[1], 1)):
                            drift.add(pair, sign)
                        better = True
                        break
                if first not in chosen:
                    break
        if not better:
            return


def _rotate(
    chosen: set[Meeting],
    near: list[list[int]],
    keep: set[Meeting],
    drift: _Drift,
    looked: list[int],
) -> bool:
    """One better draw that takes three or four meetings changing together, if there is one.

    Follows a chain from each costly meeting: drop it, give one of its teams someone nearer, drop
    one of theirs, and so on until the chain closes. A chain is given up once it has gained nothing,
    and the whole search once it has ``looked`` far enough.
    """
    cost = drift.cost
    partners: list[list[int]] = [[] for _ in near]
    for a, b in chosen:
        partners[a].append(b)
        partners[b].append(a)

    def total(teams: set[int], pairs: list[Meeting]) -> float:
        return drift.of(tuple(teams)) + sum(map(cost, pairs))

    def follow(root: int, end: int, out: list[Meeting], add: list[Meeting], gain: float) -> bool:
        if len(out) > 1:
            closing = _pair(root, end)
            free = closing not in chosen and closing not in add and root in near[end]
            if free and gain - cost(closing) > 1e-9:
                new = [*add, closing]
                teams = {t for pair in out for t in pair}
                before = total(teams, out)
                for pair in out:
                    drift.add(pair, -1)
                for pair in new:
                    drift.add(pair, 1)
                if total(teams, new) < before - 1e-9:
                    chosen.difference_update(out)
                    chosen.update(new)
                    return True
                for pair in new:
                    drift.add(pair, -1)
                for pair in out:
                    drift.add(pair, 1)
        looked[0] += 1
        if len(out) == 4 or looked[0] > _LOOKS:
            return False
        for nearer in near[end]:
            fresh = _pair(end, nearer)
            left = gain - cost(fresh)
            if nearer == root or left <= 0 or fresh in chosen or fresh in add:
                continue
            for dropped in partners[nearer]:
                old = _pair(nearer, dropped)
                if old in out or old in keep or dropped == end:
                    continue
                if follow(root, dropped, [*out, old], [*add, fresh], left + cost(old)):
                    return True
        return False

    for pair in sorted(chosen - keep, key=lambda p: (-cost(p), p)):
        if cost(pair) > 0:
            for root, end in (pair, pair[::-1]):
                if follow(root, end, [pair], [], cost(pair)):
                    return True
    return False


def _path(
    start: int,
    chosen: set[Meeting],
    left: list[int],
    near: list[list[int]],
    rng: random.Random,
    keep: set[Meeting],
) -> list[int] | None:
    """A path from ``start`` that adds, drops, adds ... meetings.

    It ends on adding one for another short team, or else on dropping one from a team at least two
    better off than ``start``.
    """
    passing: list[int] | None = None
    before: dict[tuple[int, bool], tuple[int, bool] | None] = {(start, False): None}
    queue = deque([(start, False)])
    while queue:
        here = queue.popleft()
        team, arrived_by_adding = here
        options = list(near[team])
        rng.shuffle(options)
        for other in options:
            if (_pair(team, other) in chosen) is not arrived_by_adding:
                continue  # add meetings that aren't chosen, drop ones that are
            if arrived_by_adding and _pair(team, other) in keep:
                continue
            step = (other, not arrived_by_adding)
            if step in before:
                continue
            before[step] = here
            ends = step[1] and left[other] > (1 if other == start else 0)
            passes = not step[1] and passing is None and left[other] <= left[start] - 2
            if ends or passes:
                path = [other]
                back: tuple[int, bool] | None = here
                while back is not None:
                    path.append(back[0])
                    back = before[back]
                path.reverse()
                used = [_pair(u, v) for u, v in zip(path, path[1:], strict=False)]
                if len(set(used)) == len(used):
                    if ends:
                        return path
                    passing = path
                elif ends:
                    del before[step]
                    continue
            queue.append(step)
    return passing


def _pair(a: int, b: int) -> Meeting:
    return (a, b) if a < b else (b, a)
