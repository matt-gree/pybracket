"""Who hosts each match.

The rule: a team's first two matches are one at home and one away, so are its next two, and so on.
That can always be done, whatever the schedule. Join two matches when they are such a pair for some
team. A match has two teams, so it is joined to at most two others, and the joined matches form
lines and loops. Walk along one and let each match's host be the team it shares with the match
before: every team met on the way is then away in one match and at home in the next, and a loop
closes the same way, because the host it needs at the end is the one it started with.

It follows that when teams meet once, nobody plays three in a row at home or away, and nobody's
home and away totals differ by more than one. Teams that meet again swap venues each time. That
comes first and can clash with the rule. Pairing matches only within one trip round the opponents
suits a full home and away season, and pairing straight through suits one with a few rematches, so
both are tried, and a search then removes any run of three that is left where it can.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from math import log
from typing import Any

__all__ = ["choose_hosts"]

_THREE = 100.0  # what three in a row costs, against 1 for two in a row


def choose_hosts(
    matches: Sequence[tuple[Any, Any, Any]], hosted: dict[int, Any], seed: int = 0
) -> list[Any]:
    """The host of each match. ``matches`` are ``(first, second, round)`` in the order played, and
    ``hosted`` gives the ones already decided, by position."""
    hosts, strain = _hosts(matches, hosted, seed, by_leg=True)
    if strain >= _THREE:
        straight, less = _hosts(matches, hosted, seed, by_leg=False)
        if less < strain:
            return straight
    return hosts


def _hosts(
    matches: Sequence[tuple[Any, Any, Any]], hosted: dict[int, Any], seed: int, *, by_leg: bool
) -> tuple[list[Any], float]:
    """One way to choose, and how lopsided its worst parts are."""
    n = len(matches)
    turns: dict[Any, list[int]] = {}
    meetings: dict[frozenset[Any], list[int]] = {}
    for i, (a, b, _) in enumerate(matches):
        turns.setdefault(a, []).append(i)
        turns.setdefault(b, []).append(i)
        meetings.setdefault(frozenset((a, b)), []).append(i)

    # flip[i] says whether match i's second team hosts. Each rule ties two matches' flips together.
    link = _Links(n)
    ground = n
    for i, host in hosted.items():
        link.tie(i, ground, host != matches[i][0])
    for same in meetings.values():
        for i, j in zip(same, same[1:], strict=False):
            link.tie(i, j, matches[i][0] == matches[j][0])
    leg = {i: k for same in meetings.values() for k, i in enumerate(same)}
    for team, mine in turns.items():
        k = 0
        while k + 1 < len(mine):
            i, j = mine[k], mine[k + 1]
            if not by_leg or leg[i] == leg[j]:
                # The team hosts exactly one: its side of the two must differ once flipped.
                link.tie(i, j, (matches[i][0] == team) == (matches[j][0] == team))
                k += 1
            k += 1
    flip = [link.side(i) != link.side(ground) for i in range(n)]
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(link.root(i), []).append(i)
    groups.pop(link.root(ground), None)

    at_home = {t: [(matches[i][0] == t) != flip[i] for i in mine] for t, mine in turns.items()}
    place = {t: {i: k for k, i in enumerate(mine)} for t, mine in turns.items()}
    unit = [tuple(same) for same in meetings.values() if not any(i in hosted for i in same)]
    _settle(matches, list(groups.values()), unit, at_home, place, random.Random(seed))
    hosts = [a if at_home[a][place[a][i]] else b for i, (a, b, _) in enumerate(matches)]
    return hosts, sum(v for v in map(_strain, at_home.values()) if v >= _THREE)


class _Links:
    """Matches whose venues are tied together, and whether each is flipped against its group."""

    def __init__(self, n: int) -> None:
        self.up = list(range(n + 1))
        self.odd = [False] * (n + 1)

    def root(self, i: int) -> int:
        self.side(i)
        return self.up[i]

    def side(self, i: int) -> bool:
        path = []
        while self.up[i] != i:
            path.append(i)
            i = self.up[i]
        odd = False
        for j in reversed(path):
            odd ^= self.odd[j]
            self.up[j], self.odd[j] = i, odd
        return odd if path else False

    def tie(self, i: int, j: int, differ: bool) -> None:
        """Make two flips differ, or match. An earlier rule that says otherwise stands."""
        ri, rj = self.root(i), self.root(j)
        if ri != rj:
            odd = self.side(i) ^ self.side(j) ^ differ
            self.up[ri], self.odd[ri] = rj, odd


def _strain(row: list[bool]) -> float:
    """How lopsided one team's home and away run is: totals first, then threes, then twos."""
    apart = abs(2 * sum(row) - len(row)) - len(row) % 2
    twos = sum(a == b for a, b in zip(row, row[1:], strict=False))
    threes = sum(a == b == c for a, b, c in zip(row, row[1:], row[2:], strict=False))
    return 4 * _THREE * apart + _THREE * threes + twos


def _settle(
    matches: Sequence[tuple[Any, Any, Any]],
    groups: list[list[int]],
    pairs: list[tuple[int, ...]],
    at_home: dict[Any, list[bool]],
    place: dict[Any, dict[int, int]],
    rng: random.Random,
) -> None:
    """Flip whole groups to break up back-to-backs, then anything at all if threes are left."""

    def flip(which: Sequence[int]) -> None:
        for i in which:
            for t in matches[i][:2]:
                at_home[t][place[t][i]] ^= True

    def attempt(which: Sequence[int], slack: float = 0.0) -> float | None:
        """Flip these if it helps (or hurts by less than ``slack``), and say what changed."""
        teams = {t for i in which for t in matches[i][:2]}
        before = sum(_strain(at_home[t]) for t in teams)
        flip(which)
        change = sum(_strain(at_home[t]) for t in teams) - before
        if change < slack - 1e-9:
            return change
        flip(which)
        return None

    for _ in range(20):
        if not [g for g in groups if attempt(g) is not None]:
            break

    def threes() -> bool:
        return any(_strain(row) >= _THREE for row in at_home.values())

    if not threes() or not pairs:
        return
    best = {t: list(row) for t, row in at_home.items()}
    moves = [*pairs, *groups]
    now = least = sum(map(_strain, best.values()))
    steps = min(12000, 150 * len(pairs))
    for step in range(steps):
        heat = 1.2 * _THREE * (1 - step / steps) ** 2
        change = attempt(rng.choice(moves), slack=-heat * log(rng.random() or 1e-12))
        if change is None:
            continue
        now += change
        if now < least - 1e-9:
            least, best = now, {t: list(row) for t, row in at_home.items()}
            if not threes():
                break
    for t, row in best.items():
        at_home[t][:] = row
