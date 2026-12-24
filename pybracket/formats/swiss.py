from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..advancement.engine import (
    PLAYED_RESULTS,
    UnwindSignal,
    drop_games,
    guard_ended,
    report_result_unrecorded,
    settle_initial,
    unwind_game_unguarded,
    unwind_result_unguarded,
)
from ..errors import (
    BracketStateError,
    MatchNotFoundError,
    ParticipantNotFoundError,
    SwissRoundIncompleteError,
    ValidationError,
)
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import (
    AdvancementType,
    BracketSide,
    BracketState,
    ByeCredit,
    MatchStatus,
    PairingMethod,
    SwissEditPolicy,
)
from ..models.match import Match
from ..models.participant import Participant
from ..models.points import PointsSystem
from ..models.round import Round
from ..models.series import apply_series, series_for
from ..naming.round_names import swiss_round_name
from ..pairing.buchholz import buchholz_fold_pairings
from ..pairing.dutch import dutch_pairings
from ..pairing.monrad import monrad_pairings
from ..tiebreakers.base import StandingsContext, Tiebreaker
from ..tiebreakers.buchholz import BuchholzTiebreaker
from ..tiebreakers.head_to_head import HeadToHeadTiebreaker
from ..tiebreakers.standings import _points_system, serialize_tiebreakers
from ..tiebreakers.win_count import WinCountTiebreaker
from ..utils.math import recommend_swiss_rounds
from ..utils.validation import validate_participants
from .base import IdGen, make_match

__all__ = [
    "generate_swiss",
    "advance_swiss_round",
    "SwissEditImpact",
    "swiss_edit_impact",
    "unwind_swiss_result",
    "unwind_swiss_game",
    "edit_swiss_result",
]


def _default_swiss_tiebreakers() -> list[Tiebreaker]:
    return [WinCountTiebreaker(), BuchholzTiebreaker(), HeadToHeadTiebreaker()]


PairingFn = Callable[
    [list[Participant], dict[Any, float], set[frozenset[Any]], set[Any], bool],
    tuple[list[tuple[Any, Any]], Any],
]


def _pairing_fn(method: PairingMethod) -> PairingFn:
    # BUCHHOLZ resolves to Dutch here because this covers round 1 only: no games have been
    # played, so no schedule has a difficulty yet, and the CS2 shape opens with a seed split.
    # advance_swiss_round routes BUCHHOLZ to the fold pairer for every later round.
    return monrad_pairings if method is PairingMethod.MONRAD else dutch_pairings


def _accelerated(
    scores: dict[Any, float], participants: list[Participant], bump: float
) -> dict[Any, float]:
    """FIDE-style acceleration (simplified): the top half of the field by seed carries one
    virtual win in *pairing* scores — standings never see it — so the strong meet earlier
    and fewer perfect scores survive. Constant for the configured rounds; the FIDE Baku
    fade-out is not modelled."""
    top = sorted(participants, key=lambda p: p.seed)[: (len(participants) + 1) // 2]
    return {**scores, **{p.id: scores.get(p.id, 0.0) + bump for p in top}}


def _played_pairs(matches: list[Match]) -> set[frozenset[Any]]:
    pairs: set[frozenset[Any]] = set()
    for m in matches:
        if m.participant1_id is not None and m.participant2_id is not None:
            pairs.add(frozenset((m.participant1_id, m.participant2_id)))
    return pairs


def _bye_recipients(matches: list[Match]) -> set[Any]:
    return {
        m.winner_id
        for m in matches
        if m.status is MatchStatus.BYE and m.winner_id is not None
    }


def _apply_stored_series(b: Bracket, round_number: int) -> None:
    """Play a freshly paired round the way ``set_best_of`` said, if it said anything."""
    for m in b.matches:
        if m.round_number == round_number:
            series = series_for(b.config, m)
            if series is not None:
                apply_series(m, series)
                for r in b.rounds:
                    if r.number == round_number:
                        r.best_of = series.best_of if series.best_of > 1 else None


def _build_round(
    matches: list[Match],
    rounds: list[Round],
    id_gen: IdGen,
    round_number: int,
    pairings: list[tuple[Any, Any]],
    bye_id: Any | None,
    total_rounds: int,
    awarded: list[tuple[Any, ByeCredit]] | None = None,
) -> None:
    match_ids: list[int] = []
    for a, b in pairings:
        m = make_match(id_gen(), round_number, BracketSide.WINNERS, a, b)
        matches.append(m)
        match_ids.append(m.id)
    if bye_id is not None:
        m = make_match(id_gen(), round_number, BracketSide.WINNERS, bye_id, None)
        matches.append(m)
        match_ids.append(m.id)
    for pid, credit in awarded or []:
        m = make_match(id_gen(), round_number, BracketSide.WINNERS, pid, None)
        m.bye_credit = credit
        matches.append(m)
        match_ids.append(m.id)
    rounds.append(
        Round(
            number=round_number,
            bracket_side=BracketSide.WINNERS,
            match_ids=match_ids,
            name=swiss_round_name(round_number, total_rounds),
        )
    )


def generate_swiss(
    participants: list[Participant],
    rounds: int | None = None,
    pairing_method: PairingMethod | str = PairingMethod.DUTCH,
    tiebreakers: list[Tiebreaker] | None = None,
    allow_bye: bool = True,
    points: PointsSystem | None = None,
    accelerated_rounds: int = 0,
    state: BracketState | str = BracketState.PUBLISHED,
    audit: Audit | None = None,
) -> Bracket:
    """Generate a Swiss bracket and pair the first round (later rounds via advance_swiss_round).

    With a ``points`` system, standings rank by points, later rounds pair by points, and
    ``report_draw`` is permitted (chess-style 1/½/0: ``PointsSystem(win=1, draw=0.5)``).
    Without one, ranking and pairing use raw win counts and draws are refused.

    ``accelerated_rounds=N`` applies FIDE-style accelerated pairing for the first N rounds:
    the top half of the field by seed carries one virtual win in pairing scores (scaled to
    ``points.win`` when a points system is set), so round 1 pairs quarter 1 against quarter
    2 instead of halving the whole field. Standings never see the virtual points.

    Pass ``state=BracketState.DRAFT`` to build the bracket (round 1 paired) without locking it
    for play, so a tournament phase can review/reseed before ``publish_phase``.
    """
    validate_participants(participants)
    pairing_method = PairingMethod.coerce(pairing_method)
    if accelerated_rounds < 0:
        raise ValidationError(f"accelerated_rounds must be >= 0, got {accelerated_rounds}.")
    total_rounds = rounds if rounds is not None else recommend_swiss_rounds(len(participants))
    tb = tiebreakers if tiebreakers is not None else _default_swiss_tiebreakers()

    config: dict[str, Any] = {
        "rounds": total_rounds,
        "pairing_method": pairing_method,
        "tiebreakers": serialize_tiebreakers(tb),
        "allow_bye": allow_bye,
    }
    if points is not None:
        config["points_system"] = points
    if accelerated_rounds > 0:
        config["accelerated_rounds"] = accelerated_rounds

    scores = {p.id: 0.0 for p in participants}
    if accelerated_rounds >= 1:
        scores = _accelerated(scores, participants, points.win if points else 1.0)
    pair_fn = _pairing_fn(pairing_method)
    pairings, bye_id = pair_fn(participants, scores, set(), set(), allow_bye)

    id_gen = IdGen()
    matches: list[Match] = []
    round_list: list[Round] = []
    _build_round(matches, round_list, id_gen, 1, pairings, bye_id, total_rounds)

    bracket = Bracket(
        format="swiss",
        state=BracketState.coerce(state),
        participants=copy.deepcopy(list(participants)),
        matches=matches,
        rounds=round_list,
        config=config,
    )
    settle_initial(bracket)
    record(bracket, "generate_swiss", audit=audit)
    return bracket


def _advance_guards(bracket: Bracket) -> tuple[int, int]:
    """Shared preconditions for pairing the next round. Returns (current_round, total_rounds)."""
    if bracket.format != "swiss":
        raise BracketStateError("advance_swiss_round() requires a Swiss bracket.")
    guard_ended(bracket)
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError("Start the tournament before reporting results.")

    total_rounds = int(bracket.config["rounds"])
    current_round = max((m.round_number for m in bracket.matches), default=0)

    incomplete = [
        m
        for m in bracket.matches
        if m.round_number == current_round
        and m.status not in (MatchStatus.COMPLETED, MatchStatus.BYE)
    ]
    if incomplete:
        raise SwissRoundIncompleteError(
            f"Round {current_round} is not complete; cannot pair the next round."
        )
    if current_round >= total_rounds:
        raise BracketStateError("All Swiss rounds have already been generated.")
    return current_round, total_rounds


def _normalize_awards(
    bracket: Bracket, byes: dict[Any, ByeCredit | str] | None
) -> list[tuple[Any, ByeCredit]]:
    """Validate an awarded-byes request against the field; coerce string credits."""
    if not byes:
        return []
    known = {p.id: p for p in bracket.participants}
    out: list[tuple[Any, ByeCredit]] = []
    for pid, credit in byes.items():
        if pid not in known:
            raise ParticipantNotFoundError(
                f"Participant {pid!r} is not in this bracket.", participant_id=pid
            )
        if known[pid].withdrawn:
            raise ValidationError(
                f"Participant {pid!r} is withdrawn; a withdrawn player is not paired and "
                "needs no bye. reinstate() brings them back."
            )
        out.append((pid, ByeCredit.coerce(credit)))
    return out


def _guard_win_bye_repeats(
    bracket: Bracket, awarded: list[tuple[Any, ByeCredit]], active_ids: list[Any]
) -> None:
    """A WIN-credit bye repeated while someone has never had one is the unfair repeat.

    DRAW/ZERO awards are requested absences — a player may legitimately sit out twice —
    so only the full-point repeat is guarded.
    """
    had_bye = _bye_recipients(bracket.matches)
    never_byed = [pid for pid in active_ids if pid not in had_bye]
    repeats = [
        pid for pid, credit in awarded if credit is ByeCredit.WIN and pid in had_bye
    ]
    if repeats and never_byed:
        raise ValidationError(
            f"Participants {repeats!r} already received a bye while others have not; "
            "pass allow_repeats=True to award a second full-point bye anyway."
        )


def _advance_round_unrecorded(
    bracket: Bracket,
    awarded: list[tuple[Any, ByeCredit]] | None = None,
) -> Bracket:
    """``advance_swiss_round`` without the history entry.

    The edit policies re-pair by looping this. That re-pairing is a *consequence* of the one
    decision the caller made (edit with REGENERATE), not a series of acts they performed, so it
    must not litter the log with ``advance_swiss_round`` entries nobody asked for.
    """
    current_round, total_rounds = _advance_guards(bracket)
    b = copy.deepcopy(bracket)
    awarded = awarded or []
    sitting_out = {pid for pid, _ in awarded}
    # Pair the field that is still competing. A withdrawn player must not be paired into a round
    # they will never play: every such pairing becomes a forfeit that counts as a real result, so
    # the departed player keeps accruing a record and — worse — their score becomes noise in the
    # Buchholz of everyone they ever faced. Their played results stay on the board and still count
    # for their opponents; they are simply not scheduled again. See WITHDRAWAL_DESIGN.md.
    active = [p for p in b.participants if not p.withdrawn and p.id not in sitting_out]
    ids = [p.id for p in active]
    points = _points_system(b)
    ctx = StandingsContext(b.matches, ids, points_system=points, bye_scores_win=True)
    # Pair by points when a PointsSystem is configured (so draws count), else by raw win count.
    scores = (
        {pid: ctx.points[pid] for pid in ids}
        if points is not None
        else {pid: float(ctx.wins[pid]) for pid in ids}
    )
    if current_round + 1 <= int(b.config.get("accelerated_rounds", 0)):
        scores = _accelerated(scores, active, points.win if points else 1.0)

    method = PairingMethod(b.config["pairing_method"]) if isinstance(
        b.config["pairing_method"], str
    ) else b.config["pairing_method"]
    if method is PairingMethod.BUCHHOLZ:
        tb = BuchholzTiebreaker()
        difficulty = {pid: tb.score(pid, ctx) for pid in ids}
        pairings, bye_id = buchholz_fold_pairings(
            active,
            scores,
            _played_pairs(b.matches),
            _bye_recipients(b.matches),
            bool(b.config.get("allow_bye", True)),
            difficulty=difficulty,
        )
    else:
        pair_fn = _pairing_fn(method)
        pairings, bye_id = pair_fn(
            active,
            scores,
            _played_pairs(b.matches),
            _bye_recipients(b.matches),
            bool(b.config.get("allow_bye", True)),
        )

    next_id = max(m.id for m in b.matches) + 1
    id_gen = IdGen(start=next_id)
    _build_round(
        b.matches, b.rounds, id_gen, current_round + 1, pairings, bye_id, total_rounds,
        awarded=awarded,
    )
    _apply_stored_series(b, current_round + 1)
    settle_initial(b)
    return b


def _manual_round_unrecorded(
    bracket: Bracket,
    pairings: list[tuple[Any, Any]],
    awarded: list[tuple[Any, ByeCredit]],
    allow_repeats: bool,
) -> Bracket:
    """Build the next round from TO-supplied pairings instead of the pairing algorithm."""
    current_round, total_rounds = _advance_guards(bracket)

    for a, b_id in pairings:
        if a == b_id:
            raise ValidationError(f"Participant {a!r} cannot be paired against themselves.")
    named = [pid for pair in pairings for pid in pair] + [pid for pid, _ in awarded]
    by_id = {p.id: p for p in bracket.participants}
    unknown = [pid for pid in named if pid not in by_id]
    if unknown:
        raise ParticipantNotFoundError(
            f"Participants {unknown!r} are not in this bracket.", participant_ids=unknown
        )
    withdrawn = sorted({pid for pid in named if by_id[pid].withdrawn}, key=str)
    if withdrawn:
        raise ValidationError(
            f"Participants {withdrawn!r} are withdrawn and cannot be paired; "
            "reinstate() brings a player back."
        )
    counts = Counter(named)
    doubled = sorted((pid for pid, n in counts.items() if n > 1), key=str)
    if doubled:
        raise ValidationError(
            f"Participants {doubled!r} appear more than once in the round."
        )
    active_ids = [p.id for p in bracket.participants if not p.withdrawn]
    missing = sorted((pid for pid in active_ids if pid not in counts), key=str)
    if missing:
        raise ValidationError(
            f"Participants {missing!r} are active but not in the round: give each a "
            "pairing, or a bye via byes= (an odd field needs one)."
        )

    if not allow_repeats:
        played = _played_pairs(bracket.matches)
        rematches = [pair for pair in pairings if frozenset(pair) in played]
        if rematches:
            raise ValidationError(
                f"Pairings {rematches!r} are rematches; pass allow_repeats=True to "
                "schedule them anyway."
            )
        _guard_win_bye_repeats(bracket, awarded, active_ids)

    b = copy.deepcopy(bracket)
    id_gen = IdGen(start=max(m.id for m in b.matches) + 1)
    _build_round(
        b.matches, b.rounds, id_gen, current_round + 1, list(pairings), None, total_rounds,
        awarded=awarded,
    )
    _apply_stored_series(b, current_round + 1)
    settle_initial(b)
    return b


def advance_swiss_round(
    bracket: Bracket,
    *,
    pairings: list[tuple[Any, Any]] | None = None,
    byes: dict[Any, ByeCredit | str] | None = None,
    allow_repeats: bool = False,
    audit: Audit | None = None,
) -> Bracket:
    """Generate the next Swiss round's pairings. Raises if the current round is incomplete.

    ``byes`` awards named players a bye for the round instead of pairing them —
    ``ByeCredit.WIN`` (full point), ``DRAW`` (the chess half-point bye), or ``ZERO``
    (absence, no credit) — and the algorithm pairs everyone else as usual.

    ``pairings`` overrides the pairing algorithm entirely: the round is built exactly as
    given (with ``byes`` covering anyone not paired). This is the escape hatch for pairing
    rules the library does not model — club avoidance, protected pairings, an external
    FIDE engine: compute the pairings however you like and hand them in, e.g.
    ``advance_swiss_round(b, pairings=my_pairing_fn(b))``. Every active player must appear
    exactly once across ``pairings`` and ``byes``. Rematches and repeated full-point byes
    are refused unless ``allow_repeats=True``; Swiss-invariant enforcement stays on by
    default even when the TO is driving.

    Awarded byes sit on the board like any bye, so a later ``edit_swiss_result`` with a
    REGENERATE policy re-pairs the rounds it drops *algorithmically* — re-award if wanted.
    """
    awarded = _normalize_awards(bracket, byes)
    if pairings is None:
        if not allow_repeats:
            active_ids = [p.id for p in bracket.participants if not p.withdrawn]
            _guard_win_bye_repeats(bracket, awarded, active_ids)
        b = _advance_round_unrecorded(bracket, awarded=awarded)
    else:
        b = _manual_round_unrecorded(bracket, pairings, awarded, allow_repeats)
    data: dict[str, Any] = {"round_number": _max_round(b)}
    if pairings is not None:
        data["manual"] = True
    # A rematch the pairing could not avoid is still a fact the organizer should see, so it is
    # named in the round's history rather than left for someone to notice on the board.
    before = _played_pairs(bracket.matches)
    rematches = [
        [m.participant1_id, m.participant2_id]
        for m in b.matches
        if m.round_number == data["round_number"]
        and m.participant1_id is not None
        and m.participant2_id is not None
        and frozenset((m.participant1_id, m.participant2_id)) in before
    ]
    if rematches:
        data["rematches"] = rematches
    if awarded:
        data["byes"] = [[pid, credit.value] for pid, credit in awarded]
    record(b, "advance_swiss_round", data=data, audit=audit)
    return b


# --------------------------------------------------------------------------------------
# Editing a result in a round that has already been paired past
# --------------------------------------------------------------------------------------
#
# Swiss has no next-match pointers, so the engine's unwind cascade cannot reach the damage a
# corrected result does: later rounds were *paired* from the standings that result feeds. Fixing
# round 2 after round 3 is on the board is a scheduling decision, not an arithmetic one — void
# real games, or keep pairings the algorithm would no longer produce? The library refuses to
# choose (see SwissEditPolicy); it reports the consequences and applies the caller's choice.


def _max_round(bracket: Bracket) -> int:
    return max((m.round_number for m in bracket.matches), default=0)


def _has_result(m: Match) -> bool:
    """A real, played outcome. A bye is structural — regenerating a round reassigns it."""
    return m.advancement_type in PLAYED_RESULTS


def _require_swiss_match(bracket: Bracket, match_id: int) -> Match:
    if bracket.format != "swiss":
        raise BracketStateError("This operation requires a Swiss bracket.")
    for m in bracket.matches:
        if m.id == match_id:
            return m
    raise MatchNotFoundError(f"Match {match_id} not in bracket.", match_id=match_id)


def _pair_conflicts(bracket: Bracket) -> list[str]:
    """Swiss invariants a pairing set can violate: a pair meeting twice, or a repeated bye."""
    seen: Counter[frozenset[Any]] = Counter(
        frozenset((m.participant1_id, m.participant2_id))
        for m in bracket.matches
        if m.participant1_id is not None and m.participant2_id is not None
    )
    name = {p.id: p.name for p in bracket.participants}
    out = [
        f"rematch: {' vs '.join(sorted(str(name.get(pid, pid)) for pid in pair))} "
        f"is scheduled {n} times"
        for pair, n in sorted(seen.items(), key=lambda kv: str(sorted(map(str, kv[0]))))
        if n > 1
    ]
    byes: Counter[Any] = Counter(
        m.participant1_id
        for m in bracket.matches
        if m.participant1_id is not None and m.participant2_id is None
    )
    out.extend(
        f"duplicate bye: {name.get(pid, pid)} receives {n} byes"
        for pid, n in sorted(byes.items(), key=lambda kv: str(kv[0]))
        if n > 1
    )
    return out


def _drop_rounds_after(b: Bracket, round_number: int) -> list[UnwindSignal]:
    """Remove every match after ``round_number``, signalling each real result thrown away."""
    signals = [
        UnwindSignal(m.id, {**m.metadata, "swiss_edit": "voided"}, tuple(m.games))
        for m in b.matches
        if m.round_number > round_number and _has_result(m)
    ]
    b.matches = [m for m in b.matches if m.round_number <= round_number]
    b.rounds = [r for r in b.rounds if r.number <= round_number]
    return signals


def _repair_up_to(b: Bracket, target_round: int) -> Bracket:
    """Re-pair rounds from the current frontier up to ``target_round``, standings-fresh.

    Stops early if the frontier round is incomplete — a pure unwind leaves the edited round
    unreported, so the caller re-reports and calls ``advance_swiss_round`` themselves.
    """
    while _max_round(b) < target_round:
        current = _max_round(b)
        if any(
            m.round_number == current
            and m.status not in (MatchStatus.COMPLETED, MatchStatus.BYE)
            for m in b.matches
        ):
            break
        b = _advance_round_unrecorded(b)
    return b


def _swap_entrants_after(
    b: Bracket, round_number: int, a: Any, c: Any
) -> list[UnwindSignal]:
    """Trade ``a`` and ``c`` wherever they appear after ``round_number`` (in place).

    A later match that already has a result and is touched by the swap has that result voided:
    its winner may no longer even be in the match.
    """
    signals: list[UnwindSignal] = []
    for m in b.matches:
        if m.round_number <= round_number:
            continue
        touched = False
        for slot in ("participant1_id", "participant2_id"):
            val = getattr(m, slot)
            if val == a:
                setattr(m, slot, c)
                touched = True
            elif val == c:
                setattr(m, slot, a)
                touched = True
        if touched and (_has_result(m) or m.games):
            signals.append(
                UnwindSignal(m.id, {**m.metadata, "swiss_edit": "voided_by_swap"}, tuple(m.games))
            )
            m.winner_id = None
            m.loser_id = None
            m.advancement_type = None
            drop_games(b, m)
            m.stats, m.decided_in = {}, None
            m.status = MatchStatus.READY
    return signals


def _apply_edit_policy(
    b: Bracket, edited_round: int, policy: SwissEditPolicy, pair: tuple[Any, Any]
) -> tuple[Bracket, list[UnwindSignal]]:
    """Bring the rounds after ``edited_round`` into line with ``policy``. Returns a new bracket."""
    target = _max_round(b)
    if target <= edited_round or policy is SwissEditPolicy.KEEP:
        return b, []

    if policy is SwissEditPolicy.SWAP:
        a, c = pair
        signals = _swap_entrants_after(b, edited_round, a, c)
        signals.extend(
            UnwindSignal(match_id=-1, metadata={"swiss_edit": "conflict", "detail": detail})
            for detail in _pair_conflicts(b)
        )
        settle_initial(b)
        return b, signals

    if policy is SwissEditPolicy.REGENERATE:
        cut = edited_round
    else:  # REGENERATE_UNPLAYED — keep later rounds whose games were actually played.
        played = [m.round_number for m in b.matches if m.round_number > edited_round and _has_result(m)]
        cut = max(played, default=edited_round)

    signals = _drop_rounds_after(b, cut)
    return _repair_up_to(b, target), signals


@dataclass(frozen=True)
class SwissEditImpact:
    """What correcting a result would do to the rounds already paired after it.

    Everything here is a *preview* — no bracket is modified. Hand it to the organizer so the
    :class:`~pybracket.SwissEditPolicy` they pick is an informed one.
    """

    round_number: int  # the round the edited match sits in
    later_rounds: list[int] = field(default_factory=list)  # already-paired rounds after it
    voided_by_regenerate: list[int] = field(default_factory=list)  # match ids REGENERATE discards
    regenerate_unplayed_from: int = 0  # first round REGENERATE_UNPLAYED would re-pair (0 = none)
    pairings_would_change: bool = False  # would fresh pairings differ from what is on the board?
    swap_conflicts: list[str] = field(default_factory=list)  # rematches/byes SWAP would create

    @property
    def is_noop(self) -> bool:
        """True when no later round exists, so every policy is equivalent."""
        return not self.later_rounds


def _pairing_set(bracket: Bracket, after_round: int) -> set[tuple[int, frozenset[Any]]]:
    return {
        (
            m.round_number,
            frozenset(
                pid for pid in (m.participant1_id, m.participant2_id) if pid is not None
            ),
        )
        for m in bracket.matches
        if m.round_number > after_round
    }


def swiss_edit_impact(
    bracket: Bracket,
    match_id: int,
    new_winner_id: Any | None = None,
) -> SwissEditImpact:
    """Preview what each :class:`~pybracket.SwissEditPolicy` would do, without touching anything.

    ``new_winner_id`` is the corrected result being considered (omit it to preview a pure unwind).
    """
    m = _require_swiss_match(bracket, match_id)
    r = m.round_number
    later = sorted({x.round_number for x in bracket.matches if x.round_number > r})
    if not later:
        return SwissEditImpact(round_number=r)

    voided = [x.id for x in bracket.matches if x.round_number > r and _has_result(x)]
    played_rounds = [x.round_number for x in bracket.matches if x.round_number > r and _has_result(x)]
    cut = max(played_rounds, default=r)
    unplayed_from = cut + 1 if cut < _max_round(bracket) else 0

    # Simulate the corrected result, then probe each policy. _apply_edit_policy and
    # _swap_entrants_after both mutate what they are handed, so every probe gets its own copy.
    changed = False
    conflicts: list[str] = []
    if new_winner_id is not None:
        probe, _ = unwind_result_unguarded(bracket, match_id)
        probe = report_result_unrecorded(probe, match_id, new_winner_id)

        regen, _ = _apply_edit_policy(
            copy.deepcopy(probe), r, SwissEditPolicy.REGENERATE, _entrants(m)
        )
        changed = _pairing_set(regen, r) != _pairing_set(bracket, r)

        swapped = copy.deepcopy(probe)
        _swap_entrants_after(swapped, r, *_entrants(m))
        conflicts = _pair_conflicts(swapped)

    return SwissEditImpact(
        round_number=r,
        later_rounds=later,
        voided_by_regenerate=voided,
        regenerate_unplayed_from=unplayed_from,
        pairings_would_change=changed,
        swap_conflicts=conflicts,
    )


def _entrants(m: Match) -> tuple[Any, Any]:
    return (m.participant1_id, m.participant2_id)


def _cascade(signals: list[UnwindSignal], match_id: int) -> list[int]:
    """The other matches an edit disturbed — the consequence, kept in the one event's data."""
    return [s.match_id for s in signals if s.match_id not in (match_id, -1)]


def unwind_swiss_result(
    bracket: Bracket,
    match_id: int,
    policy: SwissEditPolicy | str,
    *,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Clear a Swiss result, applying ``policy`` to the rounds already paired after it.

    The edited round is left incomplete, so ``REGENERATE``/``REGENERATE_UNPLAYED`` drop the
    stale rounds but cannot re-pair them yet: re-report the result, then call
    ``advance_swiss_round``. Use :func:`edit_swiss_result` to correct and re-pair in one step.
    """
    policy = SwissEditPolicy.coerce(policy)
    m = _require_swiss_match(bracket, match_id)
    pair = _entrants(m)
    round_number = m.round_number
    b, signals = unwind_result_unguarded(bracket, match_id)
    b, extra = _apply_edit_policy(b, round_number, policy, pair)
    signals = signals + extra
    record(b, "unwind_swiss_result", target=match_id,
           data={"policy": policy.value, "cascaded": _cascade(signals, match_id)},
           audit=audit)
    return b, signals


def unwind_swiss_game(
    bracket: Bracket,
    match_id: int,
    policy: SwissEditPolicy | str,
    *,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Pop the last game of a Swiss series, applying ``policy`` to rounds paired after it.

    Only a *clinching* game needs a policy — it un-decides the match and so moves the standings
    later rounds were paired from. A mid-series pop decides nothing, leaves the standings alone,
    and the policy is ignored.
    """
    policy = SwissEditPolicy.coerce(policy)
    m = _require_swiss_match(bracket, match_id)
    pair = _entrants(m)
    round_number = m.round_number
    decided = m.status is MatchStatus.COMPLETED
    b, signals = unwind_game_unguarded(bracket, match_id)
    if decided:
        b, extra = _apply_edit_policy(b, round_number, policy, pair)
        signals = signals + extra
    record(b, "unwind_swiss_game", target=match_id,
           data={"policy": policy.value if decided else None,
                 "cascaded": _cascade(signals, match_id)},
           audit=audit)
    return b, signals


def edit_swiss_result(
    bracket: Bracket,
    match_id: int,
    new_winner_id: Any,
    policy: SwissEditPolicy | str,
    advancement_type: AdvancementType | str = AdvancementType.RESULT,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    *,
    decided_in: str | None = None,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Correct a reported Swiss result, applying ``policy`` to the rounds paired after it.

    Preview the consequences with :func:`swiss_edit_impact` first — the policies differ in what
    they destroy. The returned signals name every result the edit invalidated (``swiss_edit``:
    ``voided``/``voided_by_swap``) and, for ``SWAP``, any Swiss invariant it broke
    (``swiss_edit``: ``conflict``, on the sentinel match id ``-1``).
    """
    policy = SwissEditPolicy.coerce(policy)
    m = _require_swiss_match(bracket, match_id)
    pair = _entrants(m)
    round_number = m.round_number
    b, signals = unwind_result_unguarded(bracket, match_id)
    b = report_result_unrecorded(
        b, match_id, new_winner_id, advancement_type, metadata, stats, decided_in
    )
    b, extra = _apply_edit_policy(b, round_number, policy, pair)
    signals = signals + extra
    record(b, "edit_swiss_result", target=match_id,
           data={"policy": policy.value, "new_winner_id": new_winner_id,
                 "cascaded": _cascade(signals, match_id)},
           audit=audit)
    return b, signals
