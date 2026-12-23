from __future__ import annotations

import copy
from dataclasses import replace
from typing import Any, TypeVar

from ..advancement.engine import Edit, compute_occupant_counts, settle_initial
from ..errors import ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import AdvancementType, BracketSide, BracketState, MatchStatus
from ..models.match import Match
from ..models.participant import Participant
from ..models.round import Round
from ..naming.round_names import (
    grand_final_round_name,
    losers_round_name,
    winners_round_name,
)
from ..seeding.algorithms import ORDERINGS, seed_slots
from ..seeding.byes import complete_bye_rounds, expand_byes_to_slots
from ..series import carry_series
from ..utils.math import log2_int, next_power_of_2
from ..utils.validation import validate_participants
from .base import (
    Arrange,
    IdGen,
    build_standard_bracket,
    check_elim_options,
    make_match,
    seat_by_seed,
)
from .drop_order import challonge_order, has_double_bye, late_rematch_order

__all__ = [
    "generate_double_elim",
    "seat_double_elim",
    "build_double_elim",
    "double_elim_survivor_options",
    "fold_byes",
    "unfold_byes",
]

# Double elimination supports custom byes only up to a double bye: deeper byes produce
# winners-bracket shapes whose losers-bracket drop pattern we don't model with confidence.
MAX_DOUBLE_ELIM_BYE_LEVEL = 2

T = TypeVar("T")

# A source describes where a losers-bracket slot's participant comes from.
Source = tuple[str, int]  # ('winner' | 'loser', match_id)

# Where winners bracket losers drop: "late_rematch_order", "challonge", or one ordering per drop
# round, each a name from ``ORDERINGS`` or the winners matches by number in the order their losers
# are wanted.
Drops = str | list[str | list[int]]


def _drop_orderings(
    drops: Drops | None, round_pair_count: int, filled: list[bool] | None
) -> list[str | list[int]]:
    """How each drop round is ordered: the caller's choice, or late-rematch order.

    ``filled`` says which starting slots have a player, for a losers bracket that starts empty.
    """
    if drops is None or drops == "late_rematch_order":
        return [*late_rematch_order(round_pair_count, filled)]
    if drops == "challonge":
        return [*challonge_order(round_pair_count)]
    if isinstance(drops, str):
        raise ValidationError(
            "drops must be 'late_rematch_order', 'challonge' or a list with one ordering per "
            f"round, got {drops!r}."
        )
    counts = [2 ** (round_pair_count - 1 - i) for i in range(round_pair_count)]
    if len(drops) not in (round_pair_count, round_pair_count - 1):
        raise ValidationError(
            f"drops needs {round_pair_count} orderings for this field, for rounds of {counts} "
            f"matches (the last may be left out), got {len(drops)}."
        )
    for order, count in zip(drops, counts, strict=False):
        if isinstance(order, str):
            if order not in ORDERINGS:
                raise ValidationError(f"{order!r} is not an ordering: use {', '.join(ORDERINGS)}.")
        elif sorted(order) != list(range(1, count + 1)):
            raise ValidationError(
                f"drops: a round of {count} needs the numbers 1 to {count} once each, got {order!r}."
            )
    return [*drops, "natural"][:round_pair_count]


def _in_order(items: list[T], order: str | list[int]) -> list[T]:
    if isinstance(order, str):
        return ORDERINGS[order](items) if len(items) > 1 else items
    return [items[n - 1] for n in order]


def build_double_elim(
    ordered_slots: list[Participant | None],
    participants: list[Participant],
    grand_final_reset: bool = True,
    state: BracketState = BracketState.PUBLISHED,
    config: dict[str, Any] | None = None,
    compact: bool = True,
    survivors: int | None = None,
    drops: Drops | None = None,
    losers_slots: list[Participant | None] | None = None,
) -> Bracket:
    """Build a double-elimination bracket from a pre-ordered slot list (length = power of 2).

    When the field has byes (empty slots), the power-of-two structure contains single-occupant
    bye matches that a participant merely passes through. With ``compact`` (the default) these
    are contracted into a compact bracket with no phantom matches (see :func:`_collapse_byes`);
    pass ``compact=False`` to keep the raw padded structure (the original, always-correct layout
    that the compact form is verified against).

    ``survivors`` truncates the bracket into a *qualifier bracket*: play only enough rounds to
    leave exactly that many un-eliminated co-survivors, then stop with no champion crowned (no
    grand final). The valid cutoffs are the losers-bracket round boundaries — see
    :func:`double_elim_survivor_options`. Requires a full power-of-two field (no byes).

    ``losers_slots`` seats players straight into the losers bracket, with ``None`` for an empty
    slot. They play each other until half as many are left as started in winners, then meet the
    first round's losers. With one slot per winners slot, that is the board a field of twice the
    size would have after its first round. With more, they open with extra rounds.
    """
    size = len(ordered_slots)
    if survivors is not None:
        if any(s is None for s in ordered_slots):
            raise ValidationError(
                "survivors (truncation) requires a full power-of-two field with no byes."
            )
        valid = double_elim_survivor_options(size)
        if survivors not in valid:
            raise ValidationError(
                f"survivors must be one of {valid} for a {size}-team double elimination "
                f"(the losers-bracket round boundaries); got {survivors}."
            )
    id_gen = IdGen()

    wb_matches, wb_round_ids, wb_final_id = build_standard_bracket(
        ordered_slots, id_gen, BracketSide.WINNERS
    )
    matches: list[Match] = list(wb_matches)
    by_id: dict[int, Match] = {m.id: m for m in matches}
    num_wb_rounds = len(wb_round_ids)

    rounds: list[Round] = [
        Round(
            number=i + 1,
            bracket_side=BracketSide.WINNERS,
            match_ids=list(ids),
            name=winners_round_name(i + 1, num_wb_rounds),
        )
        for i, ids in enumerate(wb_round_ids)
    ]

    # Fewer than three participants: no losers bracket / grand final is necessary.
    if size <= 2 and losers_slots is None:
        bracket = _finalize(participants, matches, rounds, grand_final_reset, state, config)
        return _collapse_byes(bracket) if compact else bracket

    def create_lb_round(round_number: int, duels: list[tuple[Source, Source]]) -> list[int]:
        ids: list[int] = []
        for src_a, src_b in duels:
            m = make_match(id_gen(), round_number, BracketSide.LOSERS)
            matches.append(m)
            by_id[m.id] = m
            ids.append(m.id)
            for src in (src_a, src_b):
                kind, src_id = src
                if kind == "loser":
                    by_id[src_id].next_loser_match_id = m.id
                else:
                    by_id[src_id].next_winner_match_id = m.id
        return ids

    lb_round_ids: list[list[int]] = []
    lb_round_number = 1
    prev_ids: list[int] = []
    duels: list[tuple[Source, Source]] = []
    if losers_slots is None:
        # Initial LB duels: WB round-1 losers, neighbours paired up.
        round_pair_count = num_wb_rounds - 1
        losers_index = 1  # next WB round whose losers drop in
        wb_r1_losers: list[Source] = [("loser", mid) for mid in wb_round_ids[0]]
        duels = [(wb_r1_losers[i], wb_r1_losers[i + 1]) for i in range(0, len(wb_r1_losers), 2)]
    else:
        round_pair_count = num_wb_rounds
        losers_index = 0
        # Seat them, and play down to the size of the first round that losers drop into.
        for j in range(0, len(losers_slots), 2):
            pair = [p.id if p else None for p in losers_slots[j : j + 2]]
            m = make_match(id_gen(), lb_round_number, BracketSide.LOSERS, *pair)
            matches.append(m)
            by_id[m.id] = m
            prev_ids.append(m.id)
        lb_round_ids.append(prev_ids)
        lb_round_number += 1
        while len(prev_ids) > size // 2:
            duels = [
                (("winner", prev_ids[j]), ("winner", prev_ids[j + 1]))
                for j in range(0, len(prev_ids), 2)
            ]
            prev_ids = create_lb_round(lb_round_number, duels)
            lb_round_ids.append(prev_ids)
            lb_round_number += 1
    filled = [p is not None for p in ordered_slots] if losers_slots is None else None
    minor_methods = _drop_orderings(drops, round_pair_count, filled)
    if drops in (None, "late_rematch_order") and filled and has_double_bye(filled):
        # Chosen for these byes. A latecomer can fill one, and mustn't move where anybody drops.
        config = {**(config or {}), "drop_order": minor_methods}

    for i in range(round_pair_count):
        match_count = 2 ** (round_pair_count - i - 1)

        # --- Major round (already seated, for the first of a losers start) ---
        if i or losers_slots is None:
            if i:
                duels = [
                    (("winner", prev_ids[2 * j]), ("winner", prev_ids[2 * j + 1]))
                    for j in range(match_count)
                ]
            prev_ids = create_lb_round(lb_round_number, duels)
            lb_round_ids.append(prev_ids)
            lb_round_number += 1

        # --- Minor round: WB losers of the next round drop in against major winners ---
        wb_losers: list[Source] = [("loser", mid) for mid in wb_round_ids[losers_index]]
        ordered_minor = _in_order(wb_losers, minor_methods[i])
        minor_duels = [(ordered_minor[d], ("winner", prev_ids[d])) for d in range(match_count)]
        minor_ids = create_lb_round(lb_round_number, minor_duels)
        lb_round_ids.append(minor_ids)
        lb_round_number += 1
        losers_index += 1
        prev_ids = minor_ids

    lb_final_id = prev_ids[0]
    num_lb_rounds = len(lb_round_ids)
    for i, ids in enumerate(lb_round_ids):
        rounds.append(
            Round(
                number=i + 1,
                bracket_side=BracketSide.LOSERS,
                match_ids=list(ids),
                name=losers_round_name(i + 1, num_lb_rounds),
            )
        )

    # --- Grand final (+ reset slot) ---
    gf = make_match(id_gen(), 1, BracketSide.GRAND_FINAL)
    matches.append(gf)
    by_id[gf.id] = gf
    by_id[wb_final_id].next_winner_match_id = gf.id
    by_id[lb_final_id].next_winner_match_id = gf.id
    rounds.append(
        Round(
            number=1,
            bracket_side=BracketSide.GRAND_FINAL,
            match_ids=[gf.id],
            name=grand_final_round_name(1),
        )
    )

    reset = make_match(id_gen(), 2, BracketSide.GRAND_FINAL)
    matches.append(reset)
    rounds.append(
        Round(
            number=2,
            bracket_side=BracketSide.GRAND_FINAL,
            match_ids=[reset.id],
            name=grand_final_round_name(2),
        )
    )

    if survivors is not None:
        matches, rounds = _truncate_double_elim(
            matches, rounds, by_id, wb_round_ids, lb_round_ids, survivors, size
        )
        config = {**(config or {}), "truncated_to": survivors}
        return _finalize(participants, matches, rounds, grand_final_reset, state, config)

    bracket = _finalize(participants, matches, rounds, grand_final_reset, state, config)
    return _collapse_byes(bracket) if compact else bracket


def double_elim_survivor_options(field_size: int) -> list[int]:
    """Clean ``top N`` truncation cutoffs for a double-elimination field of ``field_size``.

    Each losers-bracket match eliminates exactly one player and winners-bracket matches eliminate
    none, so "N players still alive (at most one loss)" is well-defined only at the losers-bracket
    round boundaries. Returns those N in descending order (largest = earliest stop). Truncation
    needs a full power-of-two field, so a non-power-of-two ``field_size`` yields no options.
    """
    if field_size < 4 or (field_size & (field_size - 1)) != 0:
        return []
    round_pair_count = log2_int(field_size) - 1
    lb_sizes: list[int] = []
    for i in range(round_pair_count):
        match_count = 2 ** (round_pair_count - i - 1)
        lb_sizes.append(match_count)  # major round
        lb_sizes.append(match_count)  # minor round
    out: list[int] = []
    eliminated = 0
    for s in lb_sizes:
        eliminated += s
        n = field_size - eliminated
        if 2 <= n < field_size:
            out.append(n)
    return out


def _truncate_double_elim(
    matches: list[Match],
    rounds: list[Round],
    by_id: dict[int, Match],
    wb_round_ids: list[list[int]],
    lb_round_ids: list[list[int]],
    survivors: int,
    size: int,
) -> tuple[list[Match], list[Round]]:
    """Drop every match past the losers-bracket boundary that leaves ``survivors`` players alive.

    Keep losers rounds ``1..j`` (where alive == survivors) and the winners rounds that feed them
    (round 1 through ``1 + j // 2`` — the deepest WB round whose losers drop into a kept LB round);
    drop later WB/LB rounds, the grand final, and the reset. Kept matches that pointed into dropped
    matches are made terminal: their winners are the co-survivors.
    """
    lb_sizes = [len(r) for r in lb_round_ids]
    eliminated = 0
    j: int | None = None
    for k, s in enumerate(lb_sizes, start=1):
        eliminated += s
        if size - eliminated == survivors:
            j = k
            break
    if j is None:  # pragma: no cover - guarded by double_elim_survivor_options at build time
        raise ValidationError(f"survivors={survivors} is not a clean cutoff for size {size}.")

    max_wb = 1 + j // 2  # winners rounds 1..max_wb are kept (1-indexed)
    kept_ids: set[int] = set()
    for ids in wb_round_ids[:max_wb]:
        kept_ids.update(ids)
    for ids in lb_round_ids[:j]:
        kept_ids.update(ids)

    # Sever pointers into dropped matches: a kept match's winner/loser that would advance past the
    # frontier now advances nowhere (the winner becomes a co-survivor).
    for mid in kept_ids:
        m = by_id[mid]
        if m.next_winner_match_id not in kept_ids:
            m.next_winner_match_id = None
        if m.next_loser_match_id not in kept_ids:
            m.next_loser_match_id = None

    kept_matches = [m for m in matches if m.id in kept_ids]
    kept_rounds = [
        Round(
            number=r.number,
            bracket_side=r.bracket_side,
            match_ids=[mid for mid in r.match_ids if mid in kept_ids],
            name=r.name,
        )
        for r in rounds
        if any(mid in kept_ids for mid in r.match_ids)
    ]
    return kept_matches, kept_rounds


def _finalize(
    participants: list[Participant],
    matches: list[Match],
    rounds: list[Round],
    grand_final_reset: bool,
    state: BracketState,
    config: dict[str, Any] | None,
) -> Bracket:
    cfg: dict[str, Any] = {"grand_final_reset": grand_final_reset}
    if config:
        cfg.update(config)
    bracket = Bracket(
        format="double_elim",
        state=state,
        participants=copy.deepcopy(list(participants)),
        matches=matches,
        rounds=rounds,
        config=cfg,
    )
    settle_initial(bracket)
    return bracket


def _collapse_byes(bracket: Bracket) -> Bracket:
    """Contract pass-through bye matches into a compact bracket the engine plays natively.

    The power-of-two construction leaves single-occupant *bye* matches (occupant count 1, a
    participant auto-advances through) and empty *phantom* matches (count 0) wherever the field
    has byes. They never host a real contest, so we drop them: every kept match's winner/loser
    pointers are rewired to skip the removed byes, rounds are renumbered from the resulting compact
    structure (so e.g. a heavily-byed losers bracket starts at round 1 instead of mid-bracket),
    round names are rebuilt, and statuses are re-settled. A clean power-of-two field has nothing to
    collapse and is returned unchanged. Play is unaffected — a bye only ever passed its lone
    participant straight through.
    """
    counts = compute_occupant_counts(bracket, as_built=True)
    by_id = {m.id: m for m in bracket.matches}
    kept_ids = {m.id for m in bracket.matches if counts[m.id] == 2 or m.is_grand_final_reset}
    if len(kept_ids) == len(bracket.matches):
        return bracket  # clean power-of-two field: no byes to collapse

    def chase(start: int | None) -> int | None:
        """Follow winner advancement from ``start`` through removed byes to the next kept match."""
        seen: set[int] = set()
        cur = start
        while cur is not None and cur not in kept_ids and cur in by_id and cur not in seen:
            seen.add(cur)
            cur = by_id[cur].next_winner_match_id
        return cur if cur in kept_ids else None

    # Rewire kept matches past the removed byes. A winner advances via next_winner; a dropped
    # loser enters next_loser and (if that slot is a bye) byes onward through its winner.
    for mid in kept_ids:
        m = by_id[mid]
        m.next_winner_match_id = chase(m.next_winner_match_id)
        loser = m.next_loser_match_id
        m.next_loser_match_id = loser if loser in kept_ids else chase(loser)

    kept = [m for m in bracket.matches if m.id in kept_ids]

    # Renumber winners/losers rounds from the compact structure (distance to the side's final).
    # The grand final side keeps its numbering — the reset is identified by round_number == 2.
    for side in (BracketSide.WINNERS, BracketSide.LOSERS):
        side_by_id = {m.id: m for m in kept if m.bracket_side is side}
        if not side_by_id:
            continue

        def dist_to_final(m: Match, ids: dict[int, Match] = side_by_id) -> int:
            d, cur = 0, m
            while cur.next_winner_match_id in ids:
                cur = ids[cur.next_winner_match_id]
                d += 1
            return d

        dists = {m.id: dist_to_final(m) for m in side_by_id.values()}
        max_dist = max(dists.values())
        for m in side_by_id.values():
            m.round_number = max_dist - dists[m.id] + 1

    rounds = _rebuild_rounds(kept)
    new = Bracket(
        format=bracket.format,
        state=bracket.state,
        participants=list(bracket.participants),
        matches=kept,
        rounds=rounds,
        config=dict(bracket.config),
    )
    settle_initial(new)
    return new


def unfold_byes(bracket: Bracket) -> Bracket:
    """The bracket with its removed byes back in place, and everything played so far kept.

    The inverse of :func:`_collapse_byes`: the same matches under the same ids, plus the ones
    nobody had to play, so that a latecomer can take the empty side of one. A bracket that has
    them already (or never had any) is returned as it is.
    """
    now = {m.id: m for m in bracket.matches}
    if bracket.config.get("losers_start"):
        return bracket  # its first losers round was seated, so it can't be told from the results
    # The winners side is numbered first, so its final has the highest id of a full one.
    size = 1 + max(m.id for m in now.values() if m.bracket_side is BracketSide.WINNERS)
    if bracket.config.get("truncated_to") or size < 4 or set(range(1, size)) <= set(now):
        return bracket
    by_id = {p.id: p for p in bracket.participants}
    slots = [None if pid is None else by_id[pid] for pid in _seats(now, size - 1, size)]
    full = build_double_elim(
        slots,
        bracket.participants,
        compact=False,
        grand_final_reset=bool(bracket.config.get("grand_final_reset", True)),
        state=BracketState.PUBLISHED,
        drops=bracket.config.get("drop_order") or bracket.config.get("drops"),
    )
    full.config, full.events, full.seq = bracket.config, bracket.events, bracket.seq
    replay = Edit(full)
    replay.gone = set()  # what they forfeited is among the results already
    for m in full.matches:
        old = now.get(m.id)
        if old is None or old.status is not MatchStatus.COMPLETED:
            continue
        m.participant1_id, m.participant2_id = old.participant1_id, old.participant2_id
        if old.advancement_type is AdvancementType.DOUBLE_FORFEIT:
            replay.forfeit_both(m)
        else:
            assert old.advancement_type is not None
            replay.decide(m, old.winner_id, old.loser_id, old.advancement_type)
    for i, m in enumerate(full.matches):
        if m.id in now:
            full.matches[i] = replace(
                now[m.id],
                round_number=m.round_number,
                next_winner_match_id=m.next_winner_match_id,
                next_loser_match_id=m.next_loser_match_id,
            )
    return full


def fold_byes(full: Bracket, before: Bracket) -> Bracket:
    """Remove the byes again, keeping each match's series and settling the ones that are new."""
    new = _collapse_byes(full)
    new.events, new.seq = full.events, full.seq
    series = {m.id: (m.best_of, m.play_all, m.game_plan) for m in before.matches}
    carry_series(new, before)
    for m in new.matches:
        if m.id in series:
            m.best_of, m.play_all, m.game_plan = series[m.id]
    return new


def _feeders(match_id: int, size: int) -> tuple[list[int], int]:
    """The two matches a winners match draws from, and how many first-round slots each spans."""
    # Rounds are numbered one after the other: size/2 matches, then size/4, and so on.
    start, count, prev = size // 2 + 1, size // 4, 1
    while match_id >= start + count:
        prev, start, count = start, start + count, count // 2
    first = prev + 2 * (match_id - start)
    return [first, first + 1], size // (2 * count)


def _last_played(now: dict[int, Match], match_id: int, size: int) -> int | None:
    """This match or, if it was a bye that got removed, the one its player came through."""
    if match_id in now:
        return match_id
    if match_id <= size // 2:
        return None
    under = (_last_played(now, f, size) for f in _feeders(match_id, size)[0])
    return next((f for f in under if f is not None), None)


def _seats(now: dict[int, Match], match_id: int, size: int) -> list[Any]:
    """Who was seated in each first-round slot under a winners match, ``None`` for a bye."""
    m = now.get(match_id)
    if match_id <= size // 2:
        return [None, None] if m is None else [m.participant1_id, m.participant2_id]
    feeders, slots = _feeders(match_id, size)
    sources = [_last_played(now, f, size) for f in feeders]
    seated: list[Any] = []
    if m is not None:
        # Whoever did not get here by winning one of the matches below had a bye.
        arrived = {now[f].winner_id for f in sources if f is not None}
        here = (m.participant1_id, m.participant2_id)
        seated = [pid for pid in here if pid is not None and pid not in arrived]
    out: list[Any] = []
    for feeder, source in zip(feeders, sources, strict=True):
        if source is not None:
            out += _seats(now, feeder, size)
        else:
            out += [seated.pop(0) if seated else None, *[None] * (slots - 1)]
    return out


def _rebuild_rounds(matches: list[Match]) -> list[Round]:
    """Rebuild Round metadata (ids + names) from matches whose round_number has been recomputed."""
    rounds: list[Round] = []
    for side in (BracketSide.WINNERS, BracketSide.LOSERS, BracketSide.GRAND_FINAL):
        side_ms = [m for m in matches if m.bracket_side is side]
        if not side_ms:
            continue
        numbers = sorted({m.round_number for m in side_ms})
        total = len(numbers)
        for rn in numbers:
            ids = [m.id for m in side_ms if m.round_number == rn]
            if side is BracketSide.WINNERS:
                name = winners_round_name(rn, total)
            elif side is BracketSide.LOSERS:
                name = losers_round_name(rn, total)
            else:
                name = grand_final_round_name(rn)
            rounds.append(Round(number=rn, bracket_side=side, match_ids=ids, name=name))
    return rounds


def generate_double_elim(
    participants: list[Participant],
    grand_final_reset: bool = True,
    protected_seeds: int = 0,
    bye_rounds: dict[int, int] | None = None,
    survivors: int | None = None,
    compact: bool = True,
    audit: Audit | None = None,
    *,
    losers_start: int = 0,
    drops: Drops | None = None,
    state: BracketState | str = BracketState.PUBLISHED,
) -> Bracket:
    """Generate a double-elimination bracket with losers bracket and grand final.

    ``losers_start`` puts that many of the lowest seeds in the losers bracket from the start, one
    loss from going out: ``losers_start=8`` for sixteen qualifiers, the pools' top finishers in
    winners and the rest in losers. The best of them meet the weakest losers who drop in. Where they
    outnumber the places in the winners bracket, they
    play extra rounds before anyone drops down to them.

    ``drops`` chooses which losers bracket match each winners bracket loser drops into. The
    default, ``"late_rematch_order"``, puts the first possible rematch off for as long as any
    order can, and evens out the losers bracket around double byes. ``"challonge"`` is Challonge's
    layout, which is the same for most fields up to 128 players. A list says it round by round,
    starting with the first round whose losers meet players already in the losers bracket: each
    entry is an ordering's name (``"reverse"``) or the winners matches numbered from the top
    (``[2, 1, 4, 3]``), byes included.

    ``bye_rounds`` maps a seed number to the number of rounds that seed skips before its first
    winners-bracket match, exactly as in :func:`pybracket.generate_single_elim`. ``None`` keeps
    the classic behaviour (round the field up to a power of two and give the top seeds a single
    round of byes for the empty slots). Custom byes are completed into a tiling configuration
    (see :func:`pybracket.complete_bye_rounds`), then laid out on the standard power-of-two
    winners/losers structure with the byed slots left empty — the engine resolves the byes and
    suppresses the loser-drops they would otherwise feed into the losers bracket. Byes deeper
    than a double bye are rejected; use :func:`pybracket.allowable_bye_options` with
    ``max_bye_level=2`` to discover the supported configurations.

    ``compact`` (the default) contracts the pass-through bye matches a byed field produces into a
    clean structure with no phantom matches, renumbered so the losers bracket starts at round 1.
    Pass ``compact=False`` to keep the raw power-of-two padded structure (with explicit bye
    matches) — the original layout, which the compact form is proven to play identically to.
    """
    bracket = seat_double_elim(
        participants,
        grand_final_reset=grand_final_reset,
        protected_seeds=protected_seeds,
        bye_rounds=bye_rounds,
        survivors=survivors,
        compact=compact,
        losers_start=losers_start,
        drops=drops,
        state=BracketState.coerce(state),
    )
    record(bracket, "generate_double_elim", audit=audit)
    return bracket


def seat_double_elim(
    participants: list[Participant],
    *,
    grand_final_reset: bool = True,
    protected_seeds: int = 0,
    bye_rounds: dict[int, int] | None = None,
    survivors: int | None = None,
    compact: bool = True,
    losers_start: int = 0,
    drops: Drops | None = None,
    state: BracketState = BracketState.PUBLISHED,
    arrange: Arrange | None = None,
) -> Bracket:
    """``generate_double_elim`` without the history entry, for a caller that records its own act.

    ``arrange`` adjusts the seated slots. Custom byes seat strictly by seed and ignore it.
    """
    validate_participants(participants)
    check_elim_options(protected_seeds, bye_rounds, survivors)
    ordered = sorted(participants, key=lambda p: p.seed)
    losers_slots = None
    starters: list[Participant] = []
    if losers_start:
        if bye_rounds is not None or survivors is not None:
            raise ValidationError("losers_start cannot be combined with bye_rounds or survivors.")
        ordered, starters = _split_field(ordered, losers_start)
    if bye_rounds is not None:
        slots, config = _slots_for_byes(ordered, bye_rounds)
    else:
        slots = seat_by_seed(ordered, protected_seeds, arrange)
        config = {"protected_seeds": protected_seeds}
        if losers_start:
            losers_slots = _losers_slots(starters, slots, drops)
            if arrange is not None:
                arrange(losers_slots)
    if not compact:
        config["compact"] = False  # so a rebuild (reseed, with_participants) keeps the layout
    if losers_start:
        config["losers_start"] = losers_start
    if drops is not None:
        config["drops"] = copy.deepcopy(drops)
    return build_double_elim(
        slots,
        participants,
        grand_final_reset=grand_final_reset,
        state=state,
        config=config,
        compact=compact,
        survivors=survivors,
        drops=drops,
        losers_slots=losers_slots,
    )


def _split_field(
    ordered: list[Participant], losers_start: int
) -> tuple[list[Participant], list[Participant]]:
    """Who starts in the winners bracket, and who in the losers bracket, by seed."""
    winners = len(ordered) - losers_start
    if losers_start < 0 or winners < 2:
        raise ValidationError(
            f"losers_start={losers_start} doesn't fit a field of {len(ordered)}: at least 2 have "
            "to start in the winners bracket."
        )
    return ordered[:winners], ordered[winners:]


def _losers_slots(
    starters: list[Participant], winners: list[Participant | None], drops: Drops | None
) -> list[Participant | None]:
    """First-round losers bracket slots, best against worst like any other bracket.

    In the default order, starters are seated by who they can expect to meet: the weakest loser of
    the first winners round gets the best of them, and the best loser gets the weakest. ``drops``
    set by hand copies some other layout, so those start where a round of losers from a field of
    twice the size would have put them, the better seed of each pair second.
    """
    lines = len(winners) // 2  # losers matches that a first-round loser drops into
    size = max(len(winners), next_power_of_2(len(starters)))
    losing = sum(
        a is not None and b is not None for a, b in zip(winners[::2], winners[1::2], strict=True)
    )
    usual = drops not in (None, "late_rematch_order")
    # With few starters nobody plays until later, and with many they open with rounds of their own.
    if usual or not lines < losing + len(starters) or len(starters) > 2 * lines:
        return ORDERINGS["pair_flip"](seed_slots(starters, size))

    order = _drop_orderings(drops, log2_int(len(winners)), None)[0]
    expected: list[tuple[int, int]] = []  # (seed of the expected loser, line they drop into)
    empty: list[int] = []
    for line, (a, b) in enumerate(
        _in_order(list(zip(winners[::2], winners[1::2], strict=True)), order)
    ):
        if a is None or b is None:
            empty.append(line)
        else:
            expected.append((max(a.seed, b.seed), line))

    # The worst starters pair up first where there are too many for one round. After that it is one
    # round for everybody: losers, then starters, then those pairs, best against worst.
    pairs = max(0, losing + len(starters) - 2 * lines)
    alone = len(starters) - 2 * pairs
    waiting: list[list[Participant]] = [[p] for p in starters[:alone]]
    waiting += [[starters[alone + i], starters[-1 - i]] for i in range(pairs)]
    out: list[list[Participant]] = [[] for _ in range(lines)]
    passes = 2 * lines - losing - len(waiting)
    for _, line in sorted(expected)[passes:]:
        out[line] = waiting.pop()
    passes = max(0, passes - losing)
    hosts, guests = waiting[: len(empty)], waiting[len(empty) :]
    for i, (line, host) in enumerate(zip(empty, hosts, strict=True)):
        out[line] = host + (guests[len(hosts) - 1 - i] if i >= passes else [])
    return [p for seats in out for p in [*seats, None, None][:2]]


def _slots_for_byes(
    ordered: list[Participant], bye_rounds: dict[int, int]
) -> tuple[list[Participant | None], dict[str, Any]]:
    """Slots and config for a (possibly partial) per-seed bye configuration (byes <= 2).

    The request is completed into a tiling ``2**rounds`` configuration and expanded into a full
    slot list with the byed slots empty. The occupant-count engine then auto-advances bye'd seeds
    through the winners bracket and skips the loser-drops those byes would have produced, so the
    losers bracket fills exactly as it would for the equivalent non-byed field.
    """
    completion = complete_bye_rounds(len(ordered), bye_rounds)
    if max(completion.completed.values(), default=0) > MAX_DOUBLE_ELIM_BYE_LEVEL:
        raise ValidationError(
            "Double elimination supports byes of at most two rounds (a double bye). "
            "Use allowable_bye_options(n, max_bye_level=2) to see the configurations this "
            "field supports."
        )
    # By rank, not seed number: seeds may have gaps where an entrant dropped out.
    by_seed = dict(enumerate(ordered, start=1))
    slots = [
        by_seed[s] if s is not None else None for s in expand_byes_to_slots(completion.completed)
    ]
    return slots, completion.to_config()
