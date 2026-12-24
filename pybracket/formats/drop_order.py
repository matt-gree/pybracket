"""Late-rematch order: which losers bracket match each winners bracket loser drops into.

Two players who met in winners can meet again once both have dropped into the same section of the
losers bracket. This order puts the first chance of that off for as long as any order can, byes or
no byes. Up to 128 players, with skill on a bell curve, it is also close to the fairest of the
shuffles that do so without expecting more rematches than Challonge's order. Places follow skill
more closely than with Challonge's, most of all when there are byes.

Every shuffle here is one number per drop round, moving match ``m`` to place ``m ^ shuffle``.
Reversing a round, swapping its halves and reversing each half are all of that kind. Late-rematch
order shuffles each round by its number in binary, read backwards. So the first round to drop into
players already in losers swaps its halves, the second swaps the halves of each half, the third
does both, and so on.
"""

from __future__ import annotations

from collections.abc import Sequence

__all__ = ["challonge_order", "has_double_bye", "late_rematch_order"]

# Double byes are evened out by trying every first shuffle, which only small fields need.
TUNED_ROUNDS = 6


def challonge_order(rounds: int) -> list[list[int]]:
    """Challonge's order, for a losers bracket that ``rounds`` winners rounds drop into.

    Read off 71 real brackets, up to a 64-player field; past that the pattern repeats. Each round
    lists the winners matches, numbered from the top, in the order their losers are placed. It keeps
    rematches just as late up to 128 players, but not in bigger fields.
    """
    return _as_orders(_challonge_shuffles(rounds))


def late_rematch_order(rounds: int, filled: Sequence[bool] | None = None) -> list[list[int]]:
    """The default order, in the same form. ``filled`` says which starting slots have a player.

    A double bye leaves gaps in the first round to drop into players already in losers, and where
    they fall decides who gets a free pass. That round's shuffle is then chosen so that players
    who lost in the same winners round need as even a number of wins as possible, among the
    shuffles that keep rematches just as late.
    """
    shuffles = _bit_reversed(rounds)
    if filled is not None and rounds <= TUNED_ROUNDS and has_double_bye(filled):
        usual = shuffles[0]
        latest = _first_rematch(shuffles)
        options = [
            [first, *shuffles[1:]]
            for first in range(2 ** (rounds - 1))
            if _first_rematch([first, *shuffles[1:]]) >= latest
        ]
        shuffles = min(options, key=lambda s: (*_unevenness(filled, s), s[0] != usual, s[0]))
    return _as_orders(shuffles)


def _as_orders(shuffles: list[int]) -> list[list[int]]:
    count = len(shuffles)
    return [[(m ^ s) + 1 for m in range(2 ** (count - 1 - i))] for i, s in enumerate(shuffles)]


def _challonge_shuffles(rounds: int) -> list[int]:
    """Reversed, then each half reversed, then halves swapped, then as it is, and again."""
    out = []
    for i in range(rounds):
        half = 2 ** (rounds - 1 - i) // 2
        out.append([2 * half - 1, half - 1, half, 0][i % 4] if half else 0)
    return out


def _bit_reversed(rounds: int) -> list[int]:
    out = []
    for i in range(rounds):
        shuffle = 0
        for bit in range(rounds - 1 - i):
            shuffle = 2 * shuffle + ((i + 1) >> bit & 1)
        out.append(shuffle)
    return out


def _first_rematch(shuffles: list[int]) -> int:
    """The first losers round, counting every round of a full bracket, that could be a rematch.

    A player who loses in winners round ``s`` meets somebody they beat in round ``r`` as soon as
    their sections join, which is where the leading bits of the two rounds' shuffles part.
    """
    everyone = [0, *shuffles]  # the first round's losers stay where they are
    first = 2 * len(everyone)
    for s in range(1, len(everyone)):
        for r in range(s):
            apart = ((everyone[r] >> (s - r)) ^ everyone[s]).bit_length()
            first = min(first, 2 * s + 2 * apart - 1 if apart else 2 * s)
    return first


def has_double_bye(filled: Sequence[bool]) -> bool:
    """Whether anybody starts in the third winners round. ``filled`` is the starting slots."""
    return any(
        not (any(filled[i : i + 2]) and any(filled[i + 2 : i + 4]))
        for i in range(0, len(filled), 4)
    )


def _unevenness(filled: Sequence[bool], shuffles: list[int]) -> tuple[int, int]:
    """(largest gap in wins needed between losers of one winners round, most wins needed)."""
    # Each entry is [winners round lost in, losers matches played on the way to winning losers].
    Section = list[list[int]]

    def join(a: Section, b: Section) -> Section:
        if a and b:
            for entry in (*a, *b):
                entry[1] += 1
        return a + b

    dropped: list[list[Section]] = []
    here = list(filled)
    for number in range(len(shuffles) + 1):
        pairs = [(here[i], here[i + 1]) for i in range(0, len(here), 2)]
        dropped.append([[[number, 0]] if a and b else [] for a, b in pairs])
        here = [a or b for a, b in pairs]
    alive = [join(*dropped[0][i : i + 2]) for i in range(0, len(dropped[0]), 2)]
    for i, shuffle in enumerate(shuffles):
        if i:
            alive = [join(*alive[j : j + 2]) for j in range(0, len(alive), 2)]
        alive = [join(dropped[i + 1][x ^ shuffle], section) for x, section in enumerate(alive)]
    wins: dict[int, list[int]] = {}
    for number, played in alive[0]:
        wins.setdefault(number, []).append(played)
    return max(max(w) - min(w) for w in wins.values()), max(max(w) for w in wins.values())
