"""Pair an ordered field with the fewest possible rematches, preferring nearest partners.

Who may play whom is a graph: an edge joins two players who have not met. A round with no
rematches is a perfect matching of that graph, and when there is none, the fewest rematches any
round can have is ``players / 2 - (size of a maximum matching)``, because the players a maximum
matching leaves over have all met each other and can only be paired as rematches. Edmonds' blossom
algorithm finds a maximum matching in polynomial time, so the answer is exact at any size and
never needs a search budget.
"""

from __future__ import annotations

from collections import deque
from typing import Any

__all__ = ["pair_fewest_rematches"]


def pair_fewest_rematches(
    order: list[Any], played: set[frozenset[Any]]
) -> list[tuple[Any, Any]]:
    """Pair an even-length ordered list with as few rematches as possible, then nearest partners.

    Among every pairing with the fewest rematches, returns the one that gives the first player
    their nearest possible partner in ``order``, then the next unpaired player theirs, and so on.
    The caller can tell which pairs are rematches by checking them against ``played``; nothing
    here hides one.
    """
    return _pair_greedily(order, played) or _pair_exactly(order, played)


def _pair_greedily(
    order: list[Any], played: set[frozenset[Any]]
) -> list[tuple[Any, Any]] | None:
    """Each player takes the nearest partner they have not met, or None if someone has none left.

    When this completes it is already the answer: no rematches, and every choice was the nearest.
    Most real rounds end here.
    """
    pairs: list[tuple[Any, Any]] = []
    rest = list(order)
    while rest:
        x = rest.pop(0)
        for i, y in enumerate(rest):
            if frozenset((x, y)) not in played:
                pairs.append((x, rest.pop(i)))
                break
        else:
            return None
    return pairs


def _pair_exactly(order: list[Any], played: set[frozenset[Any]]) -> list[tuple[Any, Any]]:
    """Fix the pairs in order, keeping only choices that still allow the fewest rematches.

    ``mate`` is always a maximum matching of the players still to be paired. Trying a pair takes
    two players out of it, and the choice is safe if the matching can be grown back to the size
    the remaining rematch allowance requires.
    """
    n = len(order)
    unmet = [
        [j for j in range(n) if j != i and frozenset((order[i], order[j])) not in played]
        for i in range(n)
    ]
    mate: list[int | None] = [None] * n
    left = list(range(n))
    size = _grow(unmet, mate, left, n // 2)
    rematches = n // 2 - size

    pairs: list[tuple[Any, Any]] = []
    while left:
        x = left[0]
        for y in left[1:]:
            cost = 0 if y in unmet[x] else 1
            if cost > rematches:
                continue
            rest = [v for v in left if v != x and v != y]
            trial = list(mate)
            for v in (x, y):
                partner = trial[v]
                if partner is not None:
                    trial[partner] = trial[v] = None
            matched = sum(trial[v] is not None for v in rest) // 2
            needed = len(rest) // 2 - (rematches - cost)
            if matched + _grow(unmet, trial, rest, needed - matched) >= needed:
                pairs.append((order[x], order[y]))
                left, mate, rematches = rest, trial, rematches - cost
                break
        else:  # pragma: no cover - a maximum matching always leaves one safe choice
            raise AssertionError("no partner keeps the fewest rematches")
    return pairs


def _grow(adj: list[list[int]], mate: list[int | None], nodes: list[int], want: int) -> int:
    """Add up to ``want`` pairs to ``mate`` (in place) among ``nodes``; returns how many it added.

    One pass is enough: a player with no augmenting path now will not gain one later.
    """
    added = 0
    alive = set(nodes)
    for v in nodes:
        if added >= want:
            break
        if mate[v] is None and _augment(adj, mate, alive, v):
            added += 1
    return added


def _augment(adj: list[list[int]], mate: list[int | None], alive: set[int], root: int) -> bool:
    """Edmonds' blossom step: find an augmenting path from ``root`` and flip it, or return False."""
    base = list(range(len(adj)))  # the blossom each node is currently contracted into
    parent: dict[int, int] = {}
    outer = {root}
    queue = deque([root])

    def common_base(a: int, b: int) -> int:
        seen = set()
        while True:
            a = base[a]
            seen.add(a)
            m = mate[a]
            if m is None:
                break
            a = parent[m]
        while True:
            b = base[b]
            if b in seen:
                return b
            m = mate[b]
            assert m is not None  # only the root is unmatched, and the root is always in seen
            b = parent[m]

    def mark(v: int, stop: int, child: int, blossom: set[int]) -> None:
        while base[v] != stop:
            m = mate[v]
            assert m is not None
            blossom.update((base[v], base[m]))
            parent[v] = child
            child = m
            v = parent[m]

    while queue:
        v = queue.popleft()
        for to in adj[v]:
            if to not in alive or base[v] == base[to] or mate[v] == to:
                continue
            partner = mate[to]
            if to == root or (partner is not None and partner in parent):
                stop = common_base(v, to)
                blossom: set[int] = set()
                mark(v, stop, to, blossom)
                mark(to, stop, v, blossom)
                for u in alive:
                    if base[u] in blossom:
                        base[u] = stop
                        if u not in outer:
                            outer.add(u)
                            queue.append(u)
            elif to not in parent:
                parent[to] = v
                if partner is None:
                    end: int | None = to
                    while end is not None:
                        before = parent[end]
                        after = mate[before]
                        mate[end], mate[before] = before, end
                        end = after
                    return True
                outer.add(partner)
                queue.append(partner)
    return False
