"""Keep players who have already met apart in an elimination bracket, without spoiling the seeding.

Pool-mates are kept apart by trading places only with players who finished in the same place in
another pool, so nobody's draw gets worse than their finish earned. They start in the same round
too, and only trade a bye where pool-mates would otherwise open against each other.

Finishing places are seated in turn, best first. A pool has one player in each, so choosing the
seats for one place is an assignment problem with an exact answer: the fewest rematches to expect
against pool-mates already seated, then the least movement from pure seeding. Each place is then
seated again around all the others, and whole pools trade their seats, until nothing improves.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping, Sequence
from itertools import combinations, groupby
from typing import Any

from ..models.bracket import Bracket
from ..models.enums import BracketSide, MatchStatus

__all__ = ["keep_apart", "meeting_odds", "seat_apart"]


def meeting_odds(bracket: Bracket) -> Callable[[Any, Any], float]:
    """The chance that two of a bracket's players meet before the grand final, by id.

    Every match counts as even, so it depends only on where the two are now. Works for any
    elimination bracket, byes and losers starts included, and one that is already under way.
    """
    sides = (BracketSide.WINNERS, BracketSide.LOSERS)
    matches = {m.id: m for m in bracket.matches if m.bracket_side in sides}
    after = {
        m.id: [t for t in (m.next_winner_match_id, m.next_loser_match_id) if t in matches]
        for m in matches.values()
    }
    depth: dict[int, int] = {}  # matches still to come, at most: a match has more than any it feeds

    def deepest(match_id: int) -> int:
        if match_id not in depth:
            depth[match_id] = 1 + max((deepest(t) for t in after[match_id]), default=0)
        return depth[match_id]

    # Somebody whose latest match is over has no next one: they are out.
    start = {
        pid: m.id for pid, m in _entries(bracket).items() if m.status is not MatchStatus.COMPLETED
    }
    known: dict[tuple[int, int], float] = {}

    def meet(a: int, b: int) -> float:
        if a == b:
            return 1.0
        # Move whoever has further to go, so that neither passes a match the other can reach.
        if (deepest(a), a) < (deepest(b), b):
            a, b = b, a
        if (a, b) not in known:
            known[a, b] = sum(meet(t, b) for t in after[a]) / 2
        return known[a, b]

    def between(one: Any, two: Any) -> float:
        return meet(start[one], start[two]) if one in start and two in start else 0.0

    return between


def keep_apart(
    bracket: Bracket, pool_of: Mapping[Any, Hashable], place_of: Mapping[Any, int]
) -> list[Any]:
    """The seed order that keeps pool-mates apart, for a bracket built from pure seeding.

    Returns the players' ids, best seed first. ``place_of`` is each one's finish in their pool.
    """
    seeds = [p.id for p in sorted(bracket.participants, key=lambda p: p.seed)]
    sits = seat_apart(bracket, {pid: pid for pid in seeds}, pool_of, place_of)
    return [sits[seat] for seat in seeds]


def seat_apart(
    bracket: Bracket,
    waiting: Mapping[Any, Any],
    pool_of: Mapping[Any, Hashable],
    place_of: Mapping[Any, int],
) -> dict[Any, Any]:
    """Who takes each open seat of a bracket, which may already be under way.

    ``waiting`` maps the id that holds each open seat to the player it would go to by seeding alone,
    best first. Everybody else stays where they are.
    """
    seats, players = list(waiting), list(waiting.values())
    entries, odds, to_go = _entries(bracket), meeting_odds(bracket), _rounds_to_go(bracket)
    everyone = range(len(seats))
    pools = [pool_of[pid] for pid in players]
    same_pool: dict[Hashable, list[int]] = {}
    for i in everyone:
        same_pool.setdefault(pools[i], []).append(i)

    certain = len(entries) ** 2

    def weigh(meeting: float) -> float:
        """Opening against a pool-mate is worse than any number of meetings later on."""
        return certain if meeting == 1 else meeting

    between = [[weigh(odds(a, b)) if a != b else 0.0 for b in seats] for a in seats]
    # What each seat costs somebody whose pool-mates are already in the bracket for good.
    seated = {pid: pool_of[pid] for pid in entries if pid not in waiting and pid in pool_of}
    settled = {
        pool: [sum(weigh(odds(a, pid)) for pid, p in seated.items() if p == pool) for a in seats]
        for pool in {*pools}
    }

    def seat_all(keep_byes: bool) -> tuple[tuple[float, int], list[int]]:
        """What the best draw costs, and the seat each player gets."""

        def level(i: int) -> tuple[int, bool, int]:
            entry = entries[seats[i]]
            in_losers = entry.bracket_side is BracketSide.LOSERS
            return place_of[players[i]], in_losers, to_go[entry.id] if keep_byes else 0

        def alike(i: int, j: int) -> bool:
            return level(i) == level(j)

        in_order = sorted(everyone, key=level)
        places = [list(tied) for _, tied in groupby(in_order, key=level)]
        # Pools with nobody seated yet can trade all their seats at once.
        whole: dict[Hashable, list[int]] = {}
        for i in in_order:
            if pools[i] not in seated.values():
                whole.setdefault(pools[i], []).append(i)

        def prices(i: int, draw: Mapping[int, int], group: list[int]) -> list[float]:
            """The pool rematches player ``i`` can expect in each of a group's seats."""
            mates = [draw[k] for k in same_pool[pools[i]] if k != i and k in draw]
            return [settled[pools[i]][s] + sum(between[s][m] for m in mates) for s in group]

        def total(draw: Mapping[int, int]) -> tuple[float, int]:
            met = sum(prices(i, draw, [s])[0] + settled[pools[i]][s] for i, s in draw.items()) / 2
            return met, sum((i - s) ** 2 for i, s in draw.items())

        def reseat(draw: dict[int, int], group: list[int]) -> dict[int, int]:
            """Give one place's players the best of its seats, around everybody else in the draw."""
            rest = {i: s for i, s in draw.items() if i not in group}
            cost = [
                [(met, (i - s) ** 2) for met, s in zip(prices(i, rest, group), group, strict=True)]
                for i in group
            ]
            return rest | {i: group[c] for i, c in zip(group, _assign(cost), strict=True)}

        def trade(draw: dict[int, int]) -> dict[int, int]:
            """Let pools trade all their seats, which changes how far players move and nothing else."""
            names = list(whole)

            def moved(one: Hashable, two: Hashable) -> tuple[float, int]:
                pairs = list(zip(whole[one], whole[two], strict=False))
                matching = len(whole[one]) == len(whole[two]) and all(alike(i, j) for i, j in pairs)
                return (0.0 if matching else 1.0), sum((i - draw[j]) ** 2 for i, j in pairs)

            columns = _assign([[moved(one, two) for two in names] for one in names])
            return draw | {
                i: draw[j]
                for one, c in zip(names, columns, strict=True)
                for i, j in zip(whole[one], whole[names[c]], strict=True)
            }

        def swap(draw: dict[int, int]) -> dict[int, int]:
            """Let two pools trade the seats of any set of places, wherever that helps."""
            draw = dict(draw)
            for one, two in combinations(whole, 2):
                while picked := gain(draw, one, two):
                    draw |= {i: draw[j] for i, j in picked} | {j: draw[i] for i, j in picked}
            return draw

        def gain(
            draw: Mapping[int, int], one: Hashable, two: Hashable
        ) -> tuple[tuple[int, int], ...]:
            """The places that these two pools do best to trade, or none."""
            pairs = [(i, j) for i, j in zip(whole[one], whole[two], strict=False) if alike(i, j)]
            at = [(draw[i], draw[j]) for i, j in pairs]
            # What trading one place changes against another that stays: nothing if both trade.
            change = [
                [between[b][c] - between[a][c] + between[a][d] - between[b][d] for c, d in at]
                for a, b in at
            ]
            alone = [
                sum(between[b][draw[k]] - between[a][draw[k]] for k in whole[one] if k != i)
                + sum(between[a][draw[k]] - between[b][draw[k]] for k in whole[two] if k != j)
                for (i, j), (a, b) in zip(pairs, at, strict=True)
            ]
            moves = [
                (i - b) ** 2 + (j - a) ** 2 - (i - a) ** 2 - (j - b) ** 2
                for (i, j), (a, b) in zip(pairs, at, strict=True)
            ]
            best: tuple[float, int] = (0.0, 0)
            picked: tuple[int, ...] = ()
            for size in range(1, len(pairs) + 1 if len(pairs) <= 6 else 3):
                for chosen in combinations(range(len(pairs)), size):
                    met = sum(alone[x] for x in chosen) - 2 * sum(
                        change[x][y] for x, y in combinations(chosen, 2)
                    )
                    if (now := (met, sum(moves[x] for x in chosen))) < best:
                        best, picked = now, chosen
            return tuple(pairs[x] for x in picked)

        def improve(draw: dict[int, int]) -> tuple[tuple[float, int], list[int]]:
            best = total(draw)
            while True:
                for group in places:
                    draw = reseat(draw, group)
                draw = swap(trade(draw))
                if (now := total(draw)) >= best:
                    return now, [draw[i] for i in everyone]
                best = now

        greedy: dict[int, int] = {}
        for group in places:
            greedy = reseat(greedy, group)
        starts = [greedy]
        # Also from pure seeding, and with places turned round by a pool or more.
        for turn in ((0, 0), (1, 0), (1, 1), (0, 1), (2, 1)):
            starts.append(
                {
                    i: group[(c + turn[0] * n + turn[1] * (n // 2)) % len(group)]
                    for n, group in enumerate(places)
                    for c, i in enumerate(group)
                }
            )
        return min(improve(start) for start in starts)

    cost, draw = seat_all(keep_byes=True)
    if cost[0] >= certain:  # somebody opens against a pool-mate
        traded = seat_all(keep_byes=False)
        if traded[0][0] // certain < cost[0] // certain:
            draw = traded[1]
    return {seats[s]: players[i] for i, s in enumerate(draw)}


def _entries(bracket: Bracket) -> dict[Any, Any]:
    """Each player's first match, or the one after it where that was a bye."""
    out: dict[Any, Any] = {}
    for m in sorted(bracket.matches, key=lambda m: (m.round_number, m.id)):
        for pid in (m.participant1_id, m.participant2_id):
            if pid is not None:
                out[pid] = m
    return out


def _rounds_to_go(bracket: Bracket) -> dict[int, int]:
    """How many wins in a row each match is from the end of the bracket."""
    by_id = {m.id: m for m in bracket.matches}
    out: dict[int, int] = {}

    def count(match_id: int) -> int:
        if match_id not in out:
            onward = by_id[match_id].next_winner_match_id
            out[match_id] = 0 if onward is None else 1 + count(onward)
        return out[match_id]

    for match_id in by_id:
        count(match_id)
    return out


def _assign(cost: Sequence[Sequence[tuple[float, int]]]) -> list[int]:
    """The column for each row that makes the total smallest, comparing first parts first.

    The Hungarian algorithm. The odds are sums of halves of halves, so as whole numbers they and
    the tie-break fit in one exact cost.
    """
    n = len(cost)
    tie_room = 1 + sum(max(c[1] for c in row) for row in cost)
    whole = [[round(c[0] * 2**60) * tie_room + c[1] for c in row] for row in cost]
    unmatched = 1 + 2 * sum(max(row) for row in whole)
    u, v, row_of, came_from = [0] * (n + 1), [0] * (n + 1), [0] * (n + 1), [0] * (n + 1)
    for i in range(1, n + 1):
        row_of[0], col = i, 0
        slack, done = [unmatched] * (n + 1), [False] * (n + 1)
        while row_of[col]:
            done[col] = True
            row, step, nearest = row_of[col], unmatched, 0
            for j in range(1, n + 1):
                if done[j]:
                    continue
                reduced = whole[row - 1][j - 1] - u[row] - v[j]
                if reduced < slack[j]:
                    slack[j], came_from[j] = reduced, col
                if slack[j] < step:
                    step, nearest = slack[j], j
            for j in range(n + 1):
                if done[j]:
                    u[row_of[j]] += step
                    v[j] -= step
                else:
                    slack[j] -= step
            col = nearest
        while col:
            row_of[col] = row_of[came_from[col]]
            col = came_from[col]
    out = [0] * n
    for j in range(1, n + 1):
        out[row_of[j] - 1] = j - 1
    return out
