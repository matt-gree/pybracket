"""Participant withdrawal: a competitor who stops competing part-way through.

A team folding mid-season, a player dropping out of a Swiss event after round 3. What should
happen to the matches they were down to play has no single right answer — real competitions
answer it differently — so the caller owns the policy and the library owns the mechanics. See
WITHDRAWAL_DESIGN.md.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from .advancement.engine import (
    PLAYED_RESULTS,
    UnwindSignal,
    _guard_stale_swiss,
    _report_result_unrecorded,
    _unwind_result_unguarded,
    compute_occupant_counts,
    get_match,
    get_participant,
)
from .advancement.engine import _recompute_statuses as _recompute
from .errors import (
    BracketStateError,
    InvalidResultError,
    ParticipantNotFoundError,
)
from .events import record
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import AdvancementType, BracketState, MatchStatus, WithdrawalPolicy
from .models.match import Match

__all__ = [
    "WithdrawalImpact",
    "withdrawal_impact",
    "withdraw",
    "reinstate",
]

_STANDINGS_FORMATS = frozenset({"round_robin", "swiss", "league"})


# --------------------------------------------------------------------------------------
# What a policy can act on
# --------------------------------------------------------------------------------------


def _in(m: Match, pid: Any) -> bool:
    return pid in (m.participant1_id, m.participant2_id)


def _opponent(m: Match, pid: Any) -> Any:
    return m.participant2_id if m.participant1_id == pid else m.participant1_id


def _unplayed(bracket: Bracket, pid: Any) -> list[Match]:
    """The matches a policy can act on: theirs, both entrants known, no result yet.

    Both entrants known is what keeps elimination coherent. A withdrawn entrant occupies exactly
    one live match; the later matches on their path have an empty slot waiting on it, and there is
    nobody to award a forfeit to. Forfeiting the live one cascades them out and those slots fill
    with whoever really plays there.
    """
    return [
        m
        for m in bracket.matches
        if _in(m, pid)
        and m.participant1_id is not None
        and m.participant2_id is not None
        and m.status is MatchStatus.READY
    ]


def _played(bracket: Bracket, pid: Any) -> list[int]:
    """Match ids they actually played. A bye is structural, not played, so it is not here."""
    return [
        m.id for m in bracket.matches if _in(m, pid) and m.advancement_type in PLAYED_RESULTS
    ]


def _require_active(bracket: Bracket, pid: Any) -> None:
    p = get_participant(bracket, pid)
    if p is None:
        raise ParticipantNotFoundError(f"Participant {pid!r} is not in this bracket.")
    if p.withdrawn:
        raise BracketStateError(f"Participant {pid!r} has already withdrawn.")
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError(
            "Cannot withdraw from a draft bracket: nothing has been played, so regenerate "
            "without them (or reseed()) rather than recording a withdrawal."
        )


def _forfeit_stats(
    stats: dict[str, Any] | None, m: Match, pid: Any
) -> dict[str, Any] | None:
    """Re-order the caller's ``(withdrawn, opponent)`` pairs into this match's slot order.

    ``report_result``'s 2-tuple sugar is positional — ``(participant1, participant2)`` — and that
    cannot mean anything across a set of matches: a withdrawing team is participant1 in some
    fixtures and participant2 in others, so one fixed ordering would come out backwards in half of
    them. Hence withdraw's own ordering, applied per match. The explicit per-id form is refused
    for the same reason: there is no single opponent id to key it by.
    """
    if stats is None:
        return None
    out: dict[str, Any] = {}
    withdrawn_first = m.participant1_id == pid
    for name, contrib in stats.items():
        if isinstance(contrib, dict):
            raise InvalidResultError(
                f"withdraw() stats must be (withdrawn, opponent) pairs, not a per-id dict "
                f"({name!r}): the opponent differs from match to match."
            )
        mine, theirs = contrib
        out[name] = (mine, theirs) if withdrawn_first else (theirs, mine)
    return out


# --------------------------------------------------------------------------------------
# The mechanics, shared by the act and its preview
# --------------------------------------------------------------------------------------


def _apply(
    bracket: Bracket,
    pid: Any,
    policy: WithdrawalPolicy,
    stats: dict[str, Any] | None,
) -> tuple[Bracket, list[UnwindSignal], list[int]]:
    """Withdraw ``pid`` under ``policy``, without recording it. Returns (bracket, signals, ids).

    ``withdrawal_impact`` previews by running this against a throwaway copy, so the preview cannot
    drift from the act: they are the same code. (``swiss_edit_impact`` had a bug worth not
    repeating here — it probed policies against a *shared* bracket, so one probe's mutation
    poisoned the next. Everything below works on ``b``, which is already a copy.)
    """
    _require_active(bracket, pid)
    b = copy.deepcopy(bracket)

    signals: list[UnwindSignal] = []
    for m in _unplayed(b, pid):
        # A series in progress is real caller data and the policy is about to make it moot, so it
        # goes back as a signal rather than vanishing.
        if m.games:
            signals.append(
                UnwindSignal(
                    match_id=m.id,
                    metadata={**dict(m.metadata), "withdrawal": "series_voided"},
                )
            )
            m.games.clear()
            m.stats = {}

    touched = [m.id for m in _unplayed(b, pid)]

    if policy is WithdrawalPolicy.FORFEIT_REMAINING:
        for mid in touched:
            m = next(x for x in b.matches if x.id == mid)
            b = _report_result_unrecorded(
                b,
                mid,
                _opponent(m, pid),
                AdvancementType.FORFEIT,
                stats=_forfeit_stats(stats, m, pid),
            )
    else:  # VOID_REMAINING — the match existed in the structure and was never needed.
        if stats is not None:
            raise InvalidResultError(
                "VOID_REMAINING credits nobody, so stats= has nothing to attach to."
            )
        for mid in touched:
            next(x for x in b.matches if x.id == mid).status = MatchStatus.NOT_NEEDED
        _recompute(b, compute_occupant_counts(b))

    p = get_participant(b, pid)
    assert p is not None  # _require_active checked
    p.withdrawn = True
    return b, signals, touched


def withdraw(
    bracket: Bracket,
    participant_id: Any,
    policy: WithdrawalPolicy,
    *,
    stats: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Withdraw a participant, applying ``policy`` to the matches they had left to play.

    Results they already played always stand. Preview with :func:`withdrawal_impact` first.

    A forfeit is a win for the opponent and a loss for the withdrawn side, and nothing else — the
    library names no stat, and it does not know what a forfeit "should" score. If a competition
    awards a nominal scoreline, that is its own rulebook's convention: pass it as ``stats``, whose
    pairs are ordered ``(withdrawn, opponent)`` and re-ordered into each match's own slots::

        withdraw(b, team, WithdrawalPolicy.FORFEIT_REMAINING)
        withdraw(b, team, WithdrawalPolicy.FORFEIT_REMAINING, stats={"runs": (0, 9)})

    Returns the new bracket and a signal for every partial series the policy discarded, so the
    caller can scrub the game records behind them. Reverse it with :func:`reinstate`.
    """
    b, signals, touched = _apply(bracket, participant_id, policy, stats)
    # One event, not one per forfeited fixture: the caller made a single decision, and the matches
    # it touched are its consequence — which reinstate() then reads back, because nothing on the
    # board distinguishes a withdrawal's forfeit from a one-off no-show.
    record(
        b,
        "withdraw",
        target=participant_id,
        data={"policy": policy.value, "matches": touched},
        audit=audit,
    )
    return b, signals


# --------------------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WithdrawalImpact:
    """What withdrawing a participant under a policy would do. Nothing is modified.

    Hand it to the organizer so the :class:`~pybracket.WithdrawalPolicy` they pick is an informed
    one — the policies differ in who gets credited for matches nobody will play.
    """

    participant_id: Any
    policy: WithdrawalPolicy
    unplayed: list[int] = field(default_factory=list)  # match ids the policy forfeits or voids
    played: list[int] = field(default_factory=list)  # match ids already played; these stand
    series_voided: list[int] = field(default_factory=list)  # partial series it would discard
    opponents_affected: dict[Any, int] = field(default_factory=dict)  # id -> forfeit wins gained
    standings_delta: dict[Any, tuple[int, int]] = field(default_factory=dict)  # id -> (before, after)

    @property
    def is_noop(self) -> bool:
        """True when they have nothing left to play, so every policy is equivalent."""
        return not self.unplayed


def _ranks(bracket: Bracket) -> dict[Any, int]:
    from .tiebreakers.standings import get_standings

    return {s.participant_id: s.rank for s in get_standings(bracket)}


def withdrawal_impact(
    bracket: Bracket,
    participant_id: Any,
    policy: WithdrawalPolicy,
) -> WithdrawalImpact:
    """Preview what :func:`withdraw` would do, without touching anything."""
    after, signals, touched = _apply(bracket, participant_id, policy, None)

    opponents: dict[Any, int] = {}
    if policy is WithdrawalPolicy.FORFEIT_REMAINING:
        for mid in touched:
            m = get_match(bracket, mid)
            assert m is not None
            opp = _opponent(m, participant_id)
            opponents[opp] = opponents.get(opp, 0) + 1

    delta: dict[Any, tuple[int, int]] = {}
    if bracket.format in _STANDINGS_FORMATS:
        before, now = _ranks(bracket), _ranks(after)
        delta = {pid: (before[pid], now[pid]) for pid in before if before[pid] != now[pid]}

    return WithdrawalImpact(
        participant_id=participant_id,
        policy=policy,
        unplayed=touched,
        played=_played(bracket, participant_id),
        series_voided=[s.match_id for s in signals],
        opponents_affected=opponents,
        standings_delta=delta,
    )


# --------------------------------------------------------------------------------------
# Reinstate
# --------------------------------------------------------------------------------------


_REINSTATE_REMEDY = (
    "Reinstating would give that opponent's forfeit win back, moving the standings those rounds "
    "were paired from. Correcting that needs a SwissEditPolicy, which reinstate() does not yet "
    "take."
)


def _open_withdrawal(bracket: Bracket, pid: Any) -> dict[str, Any]:
    """The withdrawal still in force for ``pid``: the last one no reinstate has since undone.

    Read forward off the log rather than off a flag on the event, so the log stays append-only —
    an event records what happened at the time and is never rewritten by what happens later.
    """
    found: dict[str, Any] | None = None
    for e in bracket.events:
        if e.target != pid:
            continue
        if e.op == "withdraw":
            found = e.data
        elif e.op == "reinstate":
            found = None
    if found is None:
        raise BracketStateError(
            f"No withdrawal on record for participant {pid!r}. Only a withdrawal this bracket's "
            f"history knows about can be reinstated — nothing on the board distinguishes a "
            f"withdrawal's forfeit from a no-show the organizer meant to keep."
        )
    return found


def _require_untouched(bracket: Bracket, mid: int, pid: Any, policy: WithdrawalPolicy) -> Match:
    """Refuse to reinstate over a match the organizer has since changed by hand."""
    m = get_match(bracket, mid)
    if m is None:
        raise BracketStateError(
            f"Match {mid}, which the withdrawal of {pid!r} touched, is no longer in this bracket "
            f"(the schedule was rebuilt). Reinstating it would not put back what was taken."
        )
    if policy is WithdrawalPolicy.FORFEIT_REMAINING:
        ok = (
            m.status is MatchStatus.COMPLETED
            and m.advancement_type is AdvancementType.FORFEIT
            and m.loser_id == pid
        )
    else:
        ok = m.status is MatchStatus.NOT_NEEDED
    if not ok:
        raise BracketStateError(
            f"Match {mid} is no longer as the withdrawal of {pid!r} left it; it has been reported "
            f"or edited since. Unwind that result first, or leave the withdrawal standing."
        )
    return m


def reinstate(
    bracket: Bracket,
    participant_id: Any,
    *,
    audit: Audit | None = None,
) -> Bracket:
    """Undo a withdrawal, putting back the matches its policy settled.

    Only a withdrawal recorded in this bracket's history can be undone, and only while the matches
    it touched are still as it left them — this raises rather than clobbering an organizer's later
    correction. Their played results were never touched, so nothing about them changes.
    """
    p = get_participant(bracket, participant_id)
    if p is None:
        raise ParticipantNotFoundError(f"Participant {participant_id!r} is not in this bracket.")
    if not p.withdrawn:
        raise BracketStateError(f"Participant {participant_id!r} has not withdrawn.")

    data = _open_withdrawal(bracket, participant_id)
    policy = WithdrawalPolicy(data["policy"])
    touched: list[int] = list(data["matches"])

    for mid in touched:
        _require_untouched(bracket, mid, participant_id, policy)
        if policy is WithdrawalPolicy.FORFEIT_REMAINING:
            # The forfeit win it hands back is a real result that later Swiss rounds were paired
            # from, and no pointer links back to them. Same problem as correcting a paired-past
            # result, so the same refusal.
            _guard_stale_swiss(bracket, mid, _REINSTATE_REMEDY)

    b = copy.deepcopy(bracket)
    for mid in touched:
        if policy is WithdrawalPolicy.FORFEIT_REMAINING:
            b, _ = _unwind_result_unguarded(b, mid)
        else:
            next(x for x in b.matches if x.id == mid).status = MatchStatus.READY
    _recompute(b, compute_occupant_counts(b))

    p = get_participant(b, participant_id)
    assert p is not None
    p.withdrawn = False
    record(
        b,
        "reinstate",
        target=participant_id,
        data={"policy": policy.value, "matches": touched},
        audit=audit,
    )
    return b
