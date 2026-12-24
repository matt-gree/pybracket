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
    CONCEDED,
    Edit,
    UnwindSignal,
    compute_occupant_counts,
    drop_games,
    guard_ended,
    guard_stale_swiss,
    recompute_statuses,
)
from .advancement.queries import get_match, get_participant
from .errors import (
    BracketStateError,
    InvalidResultError,
    ParticipantNotFoundError,
    ValidationError,
)
from .events import record
from .formats.late_entry import move_clashes
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import (
    PLAYED_RESULTS,
    STANDINGS_FORMATS,
    AdvancementType,
    BracketState,
    MatchStatus,
    SwissEditPolicy,
    WithdrawalPolicy,
)
from .models.match import Match
from .models.participant import Participant
from .utils.serialization import (
    _coerce_stat_ids,
    _match_from_dict,
    _match_to_dict,
    _participant_from_dict,
    _participant_to_dict,
)

__all__ = [
    "WithdrawalImpact",
    "withdrawal_impact",
    "withdraw",
    "reinstate",
    "substitute",
]


# Where EXPUNGE is coherent. Nothing advances out of these matches — no next-match pointers — so
# removing one cannot strand a slot somebody else was filled into. See WITHDRAWAL_DESIGN.md.
_EXPUNGEABLE_FORMATS = frozenset({"round_robin", "league"})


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
        raise ParticipantNotFoundError(
            f"Participant {pid!r} is not in this bracket.", participant_id=pid
        )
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
# Expunge
# --------------------------------------------------------------------------------------


def _require_expungeable(bracket: Bracket) -> None:
    """Refuse EXPUNGE where erasing a played result would not mean anything coherent."""
    if bracket.format in _EXPUNGEABLE_FORMATS:
        return
    if bracket.format == "swiss":
        raise BracketStateError(
            "EXPUNGE is not supported for Swiss. Erasing a played result takes a whole round away "
            "from everyone who faced them, so the field ends on genuinely different round counts, "
            "and the score groups every later round was paired from stop reconciling with the "
            "standings. Repairing that needs a SwissEditPolicy, which withdraw() does not take. "
            "Use FORFEIT_REMAINING or VOID_REMAINING."
        )
    raise BracketStateError(
        f"EXPUNGE is not supported for {bracket.format!r}: you cannot un-play a bracket somebody "
        f"advanced through, because the slots the expunged entrant vacated were filled by real "
        f"people who then played real matches. Use FORFEIT_REMAINING, which concedes their live "
        f"match and cascades them out correctly."
    )


def _snapshot(bracket: Bracket, pid: Any, matches: list[Match]) -> dict[str, Any]:
    """Everything EXPUNGE is about to destroy, in serializable form.

    An event stores a snapshot only of what the engine cannot re-derive, and this is the one
    operation that qualifies: the winner, loser, advancement type, games and stats are *gone*
    from the board, so nothing can recompute them and only a copy can put them back. The other
    two policies undo from a list of match ids, because their results are still there to unwind.

    Serialized through ``_match_to_dict`` rather than deep-copied because it has to survive the
    caller's storage — an event that only round-trips in memory would be undo that stops working
    the moment somebody saves.
    """
    p = get_participant(bracket, pid)
    assert p is not None  # _require_active checked
    return {
        "participant": _participant_to_dict(p),
        "matches": [_match_to_dict(m) for m in matches],
    }


def _restore(b: Bracket, snap: dict[str, Any], match_dicts: list[dict[str, Any]]) -> None:
    """Put a snapshot's participant and ``match_dicts`` back, in their original board order.

    ``match_dicts`` is the part of the snapshot whose opponents are on the board, plus matches
    against this participant held back by earlier reinstatements (``_reinstate_expunged``).

    Nothing resets ``withdrawn`` here, because expunge never sets it: the flag exists to stop
    future pairings, and a participant who is not on the board cannot be paired. The snapshot is
    taken before the removal, of a participant ``_require_active`` has already established is not
    withdrawn, so it always carries ``withdrawn: False`` and restores competing.
    """
    p = _participant_from_dict(snap["participant"])
    b.participants.append(p)
    b.participants.sort(key=lambda x: x.seed)

    restored = [_match_from_dict(d) for d in match_dicts]
    b.matches.extend(restored)
    b.matches.sort(key=lambda m: m.id)

    # JSON object keys are always strings, so a stat dict keyed by an int participant id comes
    # back stringified — and `_coerce_bracket_stat_ids` only walks `bracket.matches` on load, not
    # the snapshots parked in `bracket.events`. Without this, reinstating a league that was saved
    # and reloaded restores {"runs": {"3": 9.0}} against participant 3.
    id_by_str = {str(x.id): x.id for x in b.participants}
    for m in restored:
        _coerce_stat_ids(m.stats, id_by_str)
        for g in m.games:
            _coerce_stat_ids(g.stats, id_by_str)

    back: dict[tuple[int, Any], list[int]] = {}
    for m in restored:
        back.setdefault((m.round_number, m.bracket_side), []).append(m.id)
    for r in b.rounds:
        add = back.get((r.number, r.bracket_side))
        if add:
            r.match_ids = sorted({*r.match_ids, *add})

    # Put them back on their division roster, re-sorting by seed to reproduce the snake-dealt
    # order regardless of how many expunges interleaved. An absent key or already-present id
    # means the snapshot predates the roster cleanup (a payload written by an older pybracket,
    # whose expunge left the roster untouched) — nothing to restore then.
    division = snap.get("division")
    rosters = b.config.get("divisions")
    if division is not None and rosters:
        d = int(division)
        if d < len(rosters) and p.id not in rosters[d]:
            seed_of = {x.id: x.seed for x in b.participants}
            rosters[d].append(p.id)
            rosters[d].sort(key=lambda x: seed_of.get(x, 0))


def _apply_expunge(
    b: Bracket, pid: Any, stats: dict[str, Any] | None
) -> tuple[Bracket, list[UnwindSignal], list[int], dict[str, Any]]:
    """Strike ``pid`` from the competition: they and every match of theirs leave the board.

    Not "mark the matches settled" — *remove* them, which is what "as if they never entered"
    means and what the standings requirement needs. A row is built for every id in
    ``bracket.participants``, so anything short of removal leaves the expunged team in the table
    with an empty record, and dropping it would mean teaching the ranking engine to special-case a
    withdrawal — a new input, when the whole shape of this feature is that ranking learns nothing
    and simply sees different matches. Gone is gone, and the table re-derives correctly for free.

    No unwind pass first, deliberately. WITHDRAWAL_DESIGN.md asks for one so a played result
    cannot corrupt whatever was resolved from it — but that danger is exactly what confines
    EXPUNGE to league and round-robin, where no match has a next-match pointer and nothing was
    ever resolved from these results. Unwinding a match we are about to delete would clear
    downstream state that does not exist. It is ceremony that looks like safety, so it is not here.
    """
    if stats is not None:
        raise InvalidResultError(
            "EXPUNGE erases the record rather than writing one, so stats= has nothing to attach to."
        )
    mine = [m for m in b.matches if _in(m, pid)]
    ids = [m.id for m in mine]
    snapshot = _snapshot(b, pid, mine)
    # A signal per removed match, carrying its own metadata: the caller's game records and match
    # rows for these are now orphaned, and this is the existing channel for telling them to scrub.
    signals = [
        UnwindSignal(m.id, {**m.metadata, "withdrawal": "expunged"}, tuple(m.games))
        for m in mine
    ]

    gone = set(ids)
    b.matches = [m for m in b.matches if m.id not in gone]
    for r in b.rounds:
        r.match_ids = [x for x in r.match_ids if x not in gone]
    b.participants = [p for p in b.participants if p.id != pid]

    # A divisioned league also names them in config["divisions"], and every division read-model
    # (division_standings, phase_results(group=), qualification) resolves ids through that roster
    # — a ghost entry there is a KeyError in the standings sort. Struck from the competition means
    # struck from the roster too; the snapshot records which division they sat in so reinstate can
    # put them back. (Which division, not which slot: two overlapping expunges shift each other's
    # positions, and rosters are seed-ordered anyway — snake assignment deals ascending — so
    # membership plus a seed sort restores the original order without positional bookkeeping.)
    rosters = b.config.get("divisions")
    if rosters:
        for d, roster in enumerate(rosters):
            if pid in roster:
                snapshot["division"] = d
                roster.remove(pid)
                break

    recompute_statuses(b, compute_occupant_counts(b))
    return b, signals, ids, {"snapshot": snapshot}


# --------------------------------------------------------------------------------------
# The mechanics, shared by the act and its preview
# --------------------------------------------------------------------------------------


def _apply(
    bracket: Bracket,
    pid: Any,
    policy: WithdrawalPolicy,
    stats: dict[str, Any] | None,
) -> tuple[Bracket, list[UnwindSignal], list[int], dict[str, Any]]:
    """Withdraw ``pid`` under ``policy``, without recording it.

    Returns the new bracket, the signals, the ids of the matches it touched, and any extra event
    data the policy needs to be undoable (EXPUNGE's snapshot; nothing for the other two).

    ``withdrawal_impact`` previews by running this against a throwaway copy, so the preview cannot
    drift from the act: they are the same code. (``swiss_edit_impact`` had a bug worth not
    repeating here — it probed policies against a *shared* bracket, so one probe's mutation
    poisoned the next. Everything below works on ``b``, which is already a copy.)
    """
    _require_active(bracket, pid)
    if policy is WithdrawalPolicy.EXPUNGE:
        _require_expungeable(bracket)
        guard_ended(bracket)
    if policy is WithdrawalPolicy.VOID_REMAINING and bracket.format not in STANDINGS_FORMATS:
        raise BracketStateError(
            f"VOID_REMAINING is not supported for {bracket.format!r}: a voided match sends nobody "
            f"on, so everyone after it would wait for an opponent who never comes. Use "
            f"FORFEIT_REMAINING, which puts the opponent through."
        )
    b = copy.deepcopy(bracket)

    if policy is WithdrawalPolicy.EXPUNGE:
        # Before the series-voiding pass below, which would clear the very games the snapshot has
        # to preserve. Expunge takes the whole match anyway, so one signal per match covers it.
        return _apply_expunge(b, pid, stats)

    signals: list[UnwindSignal] = []
    for m in _unplayed(b, pid):
        # A series in progress is real caller data and the policy is about to make it moot, so it
        # goes back as a signal rather than vanishing.
        if m.games:
            signals.append(
                UnwindSignal(m.id, {**m.metadata, "withdrawal": "series_voided"}, tuple(m.games))
            )
            drop_games(b, m)
            m.stats, m.decided_in = {}, None

    touched = [m.id for m in _unplayed(b, pid)]
    p = get_participant(b, pid)
    assert p is not None  # _require_active checked
    p.withdrawn = True  # first, so an elimination forfeits whatever match they drop into next

    if policy is WithdrawalPolicy.FORFEIT_REMAINING:
        edit = Edit(b)
        for mid in touched:
            m = edit.match(mid)
            edit.report(
                mid,
                _opponent(m, pid),
                AdvancementType.FORFEIT,
                stats=_forfeit_stats(stats, m, pid),
            )
        edit.finish()
    else:  # VOID_REMAINING — the match existed in the structure and was never needed.
        if stats is not None:
            raise InvalidResultError(
                "VOID_REMAINING credits nobody, so stats= has nothing to attach to."
            )
        edit = Edit(b)
        for mid in touched:
            edit.match(mid).status = MatchStatus.NOT_NEEDED
        edit.finish()
    return b, signals, touched, {}


def withdraw(
    bracket: Bracket,
    participant_id: Any,
    policy: WithdrawalPolicy | str,
    *,
    stats: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Withdraw a participant, applying ``policy`` to the record they leave behind.

    ``FORFEIT_REMAINING`` and ``VOID_REMAINING`` settle the matches they had left to play, and
    results already played stand. ``EXPUNGE`` strikes them from the competition entirely — they
    and all their matches leave the bracket, so the teams who played them lose those results too.
    It is league/round-robin only and raises elsewhere. ``VOID_REMAINING`` raises for an
    elimination, where whoever they were due to meet has to go through. Preview with :func:`withdrawal_impact`.

    In an elimination, a match they reach later (they had already won their way into it, or they
    drop into the losers bracket) is forfeited as soon as an opponent is known.

    A forfeit is a win for the opponent and a loss for the withdrawn side, and nothing else — the
    library names no stat, and it does not know what a forfeit "should" score. If a competition
    awards a nominal scoreline, that is its own rulebook's convention: pass it as ``stats``, whose
    pairs are ordered ``(withdrawn, opponent)`` and re-ordered into each match's own slots::

        withdraw(b, team, WithdrawalPolicy.FORFEIT_REMAINING)
        withdraw(b, team, WithdrawalPolicy.FORFEIT_REMAINING, stats={"runs": (0, 9)})

    Returns the new bracket and a signal for every match the policy discarded — a partial series
    it threw away, or, under ``EXPUNGE``, every match it removed — so the caller can scrub the
    game records behind them. Reverse it with :func:`reinstate`.
    """
    policy = WithdrawalPolicy.coerce(policy)
    b, signals, touched, extra = _apply(bracket, participant_id, policy, stats)
    # One event, not one per forfeited fixture: the caller made a single decision, and the matches
    # it touched are its consequence — which reinstate() then reads back, because nothing on the
    # board distinguishes a withdrawal's forfeit from a one-off no-show. EXPUNGE adds a snapshot,
    # because for that one the board keeps nothing to read back.
    record(
        b,
        "withdraw",
        target=participant_id,
        data={"policy": policy.value, "matches": touched, **extra},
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
    played: list[int] = field(default_factory=list)  # match ids already played
    series_voided: list[int] = field(default_factory=list)  # partial series it would discard
    opponents_affected: dict[Any, int] = field(default_factory=dict)  # id -> results gained/lost
    standings_delta: dict[Any, tuple[int, int]] = field(default_factory=dict)  # id -> (before, after)

    @property
    def is_noop(self) -> bool:
        """True when the policy would change nothing.

        ``EXPUNGE`` is never a no-op: it takes them out of the field, which moves the table even
        if they had nothing left to play. For the other two, having nothing left to play is what
        makes them equivalent — the matches they would settle do not exist.
        """
        if self.policy is WithdrawalPolicy.EXPUNGE:
            return False
        return not self.unplayed


def _ranks(bracket: Bracket) -> dict[Any, int]:
    from .tiebreakers.standings import get_standings

    return {s.participant_id: s.rank for s in get_standings(bracket)}


def withdrawal_impact(
    bracket: Bracket,
    participant_id: Any,
    policy: WithdrawalPolicy | str,
) -> WithdrawalImpact:
    """Preview what :func:`withdraw` would do, without touching anything.

    Raises for a policy this bracket cannot take (``EXPUNGE`` outside league and round-robin),
    rather than reporting an impact that could never happen.
    """
    policy = WithdrawalPolicy.coerce(policy)
    after, signals, _touched, _extra = _apply(bracket, participant_id, policy, None)

    played = _played(bracket, participant_id)
    unplayed = [m.id for m in _unplayed(bracket, participant_id)]

    # Who this costs, and how much. FORFEIT_REMAINING hands opponents free wins they did not play
    # for; EXPUNGE takes back results they *did* play for, which is the sharper edge and the
    # reason the preview exists. VOID_REMAINING credits nobody and so touches nobody.
    opponents: dict[Any, int] = {}
    counted = (
        unplayed
        if policy is WithdrawalPolicy.FORFEIT_REMAINING
        else played
        if policy is WithdrawalPolicy.EXPUNGE
        else []
    )
    for mid in counted:
        m = get_match(bracket, mid)
        assert m is not None
        opp = _opponent(m, participant_id)
        if opp is not None:  # a bye has no opponent to affect
            opponents[opp] = opponents.get(opp, 0) + 1

    delta: dict[Any, tuple[int, int]] = {}
    if bracket.format in STANDINGS_FORMATS:
        before, now = _ranks(bracket), _ranks(after)
        # `now` has no row for an expunged participant — that is the point of the policy — so this
        # reports where everyone *else* lands. `participant_id` and `policy` already say what
        # became of them, and a rank of "removed" has no honest integer.
        delta = {
            pid: (before[pid], now[pid])
            for pid in before
            if pid in now and before[pid] != now[pid]
        }

    # EXPUNGE signals every match it removes, not just the part-played ones, so this cannot be
    # read off the signals as it is for the other two: every game log of theirs goes, finished
    # series included.
    series = (
        [m.id for m in bracket.matches if _in(m, participant_id) and m.games]
        if policy is WithdrawalPolicy.EXPUNGE
        else [s.match_id for s in signals]
    )

    return WithdrawalImpact(
        participant_id=participant_id,
        policy=policy,
        unplayed=unplayed,
        played=played,
        series_voided=series,
        opponents_affected=opponents,
        standings_delta=delta,
    )


# --------------------------------------------------------------------------------------
# Reinstate
# --------------------------------------------------------------------------------------


_REINSTATE_REMEDY = (
    "Reinstating would give that opponent's forfeit win back, moving the standings those rounds "
    "were paired from — and the player coming back was left out of them entirely. Pass "
    "reinstate(..., swiss_policy=...) to say what should happen to those rounds."
)


def _require_swiss_policy_applicable(bracket: Bracket, swiss_policy: SwissEditPolicy) -> None:
    if bracket.format != "swiss":
        raise BracketStateError(
            f"swiss_policy= is only meaningful for a Swiss bracket, not {bracket.format!r}. "
            f"Nothing else pairs later rounds out of the standings a result feeds, so there is "
            f"nothing for the policy to repair."
        )
    if swiss_policy is SwissEditPolicy.SWAP:
        raise BracketStateError(
            "SwissEditPolicy.SWAP has no meaning for a reinstatement. It trades two entrants' "
            "later pairings because a result changed hands, but reinstating un-plays the match "
            "rather than giving it a new winner — so there is no swap to make, and the player "
            "coming back has no later pairings to trade, having been left out of them. Use "
            "KEEP, REGENERATE_UNPLAYED, or REGENERATE."
        )


def _repair_swiss(
    b: Bracket,
    before: Bracket,
    pid: Any,
    touched: list[int],
    swiss_policy: SwissEditPolicy,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Bring the rounds paired during ``pid``'s absence into line with ``swiss_policy``.

    The same machinery ``edit_swiss_result`` applies, from the round the withdrawal forfeited.
    Two things differ from an edit, and both are already handled rather than special-cased here:
    the match comes back *unplayed* rather than re-decided, so ``_repair_up_to`` stops at the
    incomplete frontier and leaves the re-pairing to the organizer's next ``advance_swiss_round``;
    and the reinstated player must already be un-flagged before any re-pairing runs, or the
    pairing filter would leave them out of the very rounds this is regenerating for them.
    """
    from .formats.swiss import _apply_edit_policy

    gone = set(touched)
    first = min(m.round_number for m in before.matches if m.id in gone)
    m = get_match(before, touched[0])
    assert m is not None
    return _apply_edit_policy(b, first, swiss_policy, (pid, _opponent(m, pid)))


def _open_withdrawal(bracket: Bracket, pid: Any) -> dict[str, Any] | None:
    """The withdrawal still in force for ``pid``, or None: the last one no reinstate has undone.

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
    return found


_NO_RECORD = (
    "No withdrawal on record for participant {pid!r}. Only a withdrawal this bracket's history "
    "knows about can be reinstated — nothing on the board distinguishes a withdrawal's forfeit "
    "from a no-show the organizer meant to keep."
)


_PARTIAL_HISTORY = (
    "No withdrawal of {pid!r} is among the {have} of {seq} history entries this bracket was "
    "loaded with. Reinstating reads the history: load the bracket's 'withdraw' and 'reinstate' "
    "events with it (bracket_from_dict(..., events=...)) and try again."
)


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


def _reinstate_expunged(
    bracket: Bracket,
    pid: Any,
    data: dict[str, Any],
    audit: Audit | None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Put an expunged participant and their matches back from the event's snapshot.

    The equivalent of ``_require_untouched`` for this policy is that the hole is still a hole: if
    the id or any of the match ids is back on the board, something else put it there and restoring
    over the top would duplicate it rather than undo anything.
    """
    if get_participant(bracket, pid) is not None:
        raise BracketStateError(
            f"Participant {pid!r} is in this bracket again, so the expunging of them is not what "
            f"the board now reflects. Reinstating would add them a second time."
        )
    snapshot = data.get("snapshot")
    if not snapshot:
        raise BracketStateError(
            f"The expunging of {pid!r} carries no snapshot, so there is nothing to put back. The "
            f"event predates snapshots, or its data was rewritten."
        )
    clash = sorted(mid for mid in data["matches"] if get_match(bracket, mid) is not None)
    if clash:
        raise BracketStateError(
            f"Match(es) {clash}, which the expunging of {pid!r} removed, are in this bracket "
            f"again. Reinstating would add them a second time."
        )

    # Two overlapping expunges both removed the match between them, but only the first snapshot
    # holds it. Restore a match only once both of its players are back: until then it would be a
    # live fixture against somebody who is not in the competition. The one held back here is
    # picked up from this snapshot when the other player is reinstated (`_held_for`).
    on_board = {p.id for p in bracket.participants} | {pid}
    own = [d for d in snapshot["matches"] if _names_only(d, on_board)]
    deferred = [d["id"] for d in snapshot["matches"] if not _names_only(d, on_board)]
    held = [d for d in _held_for(bracket, pid) if d["id"] not in {x["id"] for x in own}]

    b = copy.deepcopy(bracket)
    _restore(b, snapshot, own + held)
    moved = move_clashes(b, [d["id"] for d in own + held])
    recompute_statuses(b, compute_occupant_counts(b))
    record(
        b,
        "reinstate",
        target=pid,
        data={
            "policy": WithdrawalPolicy.EXPUNGE.value,
            "matches": list(data["matches"]),
            **({"deferred": deferred} if deferred else {}),
            **({"recovered": [d["id"] for d in held]} if held else {}),
            **({"moved": moved} if moved else {}),
        },
        audit=audit,
    )
    # No signals: an UnwindSignal reports data the library discarded, and restoring discards none.
    return b, []


def _names_only(match_dict: dict[str, Any], ids: set[Any]) -> bool:
    """True when every participant a serialized match names is in ``ids``."""
    named = (match_dict.get("participant1_id"), match_dict.get("participant2_id"))
    return all(x is None or x in ids for x in named)


def _held_for(bracket: Bracket, pid: Any) -> list[dict[str, Any]]:
    """Matches against ``pid`` that another participant's reinstatement held back.

    When two expunged participants met, the match sits in whichever snapshot was taken first. If
    that participant came back first, the match stayed out (its opponent was still gone); it is
    on the board in neither snapshot's view until ``pid`` returns, and this finds it. Read from
    each reinstated participant's latest expunge, since an earlier one is superseded.
    """
    latest: dict[Any, dict[str, Any]] = {}
    for e in bracket.events:
        if e.op == "withdraw" and e.data.get("policy") == WithdrawalPolicy.EXPUNGE.value:
            latest[e.target] = e.data
    present = {p.id for p in bracket.participants}
    on_board = {m.id for m in bracket.matches}
    out: list[dict[str, Any]] = []
    for other, data in latest.items():
        if other == pid or other not in present:
            continue
        for d in (data.get("snapshot") or {}).get("matches", []):
            names_pid = pid in (d.get("participant1_id"), d.get("participant2_id"))
            if d["id"] not in on_board and names_pid and _names_only(d, present | {pid}):
                out.append(d)
    return out


def reinstate(
    bracket: Bracket,
    participant_id: Any,
    *,
    swiss_policy: SwissEditPolicy | str | None = None,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Undo a withdrawal, putting back what its policy took.

    If a late entrant has been given one of their slots in the meantime, that match goes to another
    round, and the event lists it under ``"moved"``.

    Only a withdrawal recorded in this bracket's history can be undone, and only while the matches
    it touched are still as it left them — this raises rather than clobbering an organizer's later
    correction. For the two settling policies their played results were never touched, so nothing
    about those changes; for ``EXPUNGE`` the whole record comes back off the event's snapshot,
    because the board kept nothing to recompute it from.

    ``swiss_policy`` is required when reinstating into a Swiss event whose later rounds are already
    paired, and refused otherwise. Those rounds were paired from standings that the returning
    forfeit win moves, and paired from a field this player was not in, so what should become of
    them is the organizer's call — the same call, and the same vocabulary, as
    :func:`~pybracket.edit_swiss_result`:

    * ``KEEP`` — leave them exactly as paired; the player rejoins at the next unpaired round.
    * ``REGENERATE_UNPLAYED`` — tear up the trailing rounds nobody has played yet and pair them
      afresh, with the player back in the field.
    * ``REGENERATE`` — tear up *every* round after the withdrawal, played ones included. The
      results it destroys come back as signals.

    ``SWAP`` is refused: it exists to trade two entrants' later paths when a result changes hands,
    and a reinstatement un-plays the match rather than re-deciding it.

    Returns the new bracket and a signal for every result this discarded (empty unless
    ``REGENERATE`` threw away played rounds).
    """
    if swiss_policy is not None:
        swiss_policy = SwissEditPolicy.coerce(swiss_policy)
    # The log answers first, because the flag cannot answer for EXPUNGE at all: an expunged
    # participant is *supposed* to be missing from the board, so "are they there, and are they
    # flagged" is a question about the other two policies only.
    data = _open_withdrawal(bracket, participant_id)
    if data is None and len(bracket.events) < bracket.seq:
        raise BracketStateError(_PARTIAL_HISTORY.format(
            pid=participant_id, have=len(bracket.events), seq=bracket.seq))
    policy = None if data is None else WithdrawalPolicy(data["policy"])

    if swiss_policy is not None:
        _require_swiss_policy_applicable(bracket, swiss_policy)

    if policy is WithdrawalPolicy.EXPUNGE:
        assert data is not None
        guard_ended(bracket)
        return _reinstate_expunged(bracket, participant_id, data, audit)

    p = get_participant(bracket, participant_id)
    if p is None:
        raise ParticipantNotFoundError(
            f"Participant {participant_id!r} is not in this bracket.",
            participant_id=participant_id,
        )
    if not p.withdrawn:
        raise BracketStateError(f"Participant {participant_id!r} has not withdrawn.")
    if data is None or policy is None:
        raise BracketStateError(_NO_RECORD.format(pid=participant_id))
    touched: list[int] = list(data["matches"])
    if touched:
        guard_ended(bracket)

    for mid in touched:
        _require_untouched(bracket, mid, participant_id, policy)
        if policy is WithdrawalPolicy.FORFEIT_REMAINING and swiss_policy is None:
            # The forfeit win it hands back is a real result that later Swiss rounds were paired
            # from, and no pointer links back to them. Same problem as correcting a paired-past
            # result, so the same refusal — unless the caller has said what to do about it.
            guard_stale_swiss(bracket, mid, _REINSTATE_REMEDY)

    b = copy.deepcopy(bracket)
    p = get_participant(b, participant_id)
    assert p is not None
    # First, so an elimination stops forfeiting their matches. Before any re-pairing below too:
    # the pairing filter skips the withdrawn, so a player still flagged here would be left out of
    # the very rounds the policy is regenerating to include them.
    p.withdrawn = False
    signals: list[UnwindSignal] = []
    edit = Edit(b)
    for mid in touched:
        if policy is WithdrawalPolicy.FORFEIT_REMAINING:
            signals.extend(edit.unwind(mid))
        else:
            edit.match(mid).status = MatchStatus.READY
    for m in [m for m in b.matches if _in(m, participant_id)]:
        if m.metadata.get(CONCEDED) and m.winner_id != participant_id:
            guard_ended(bracket)
            touched.append(m.id)
            signals.extend(edit.unwind(m.id))
    edit.arrive(touched)  # where the opponent has withdrawn too, it now goes to this player
    edit.finish()
    moved = move_clashes(b, touched) if b.format in _EXPUNGEABLE_FORMATS else []

    if swiss_policy is not None and touched:
        b, extra = _repair_swiss(b, bracket, participant_id, touched, swiss_policy)
        signals.extend(extra)

    record(
        b,
        "reinstate",
        target=participant_id,
        data={
            "policy": policy.value,
            "matches": touched,
            # The part a TO would have to explain, so it rides in the log — the same reason
            # edit_swiss_result records its policy rather than leaving a bare re-pairing.
            **({"swiss_policy": swiss_policy.value} if swiss_policy is not None else {}),
            **({"moved": moved} if moved else {}),
        },
        audit=audit,
    )
    return b, signals


# --------------------------------------------------------------------------------------
# Substitution
# --------------------------------------------------------------------------------------


def substitute(
    bracket: Bracket,
    out_id: Any,
    replacement: Participant,
    *,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Hand a departing participant's remaining schedule to somebody else.

    The competitive identities stay separate. Every result ``out_id`` already played keeps
    their name — the newcomer starts 0-0 and accumulates only from the matches they take
    over — and both appear in standings and placements, records split at the handoff. (If
    your rulebook says a stand-in *inherits* the record, that is an identity claim about a
    persistent team, not a board operation: keep the participant id and rename it in your
    own store.)

    Works in every format, and needs no policy in Swiss: no result moves, and only the
    frontier round can hold an unplayed pairing, so no paired-past round is disturbed —
    later rounds pair the newcomer from standings, entering at zero like any late arrival.
    The leaver is marked withdrawn, which is what stops their future pairings; but a
    substitution is *not* a withdrawal — no match was settled by policy, so there is
    nothing for :func:`reinstate` to undo. To bring a substituted-out player back, pass
    their existing (withdrawn) ``Participant`` as ``replacement``: they are reactivated
    and take over the schedule instead of being added.

    A series the leaver was mid-way through is voided game-by-game so the newcomer starts
    it fresh, and each voided series comes back as a signal — scrub the game records
    behind it, exactly as with :func:`withdraw`.
    """
    p = get_participant(bracket, out_id)
    if p is None:
        raise ParticipantNotFoundError(
            f"Participant {out_id!r} is not in this bracket.", participant_id=out_id
        )
    if p.withdrawn:
        raise BracketStateError(f"Participant {out_id!r} has already withdrawn.")
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError(
            "Cannot substitute in a draft bracket: nothing has been played, so reshape "
            "the field with with_participants() instead."
        )
    guard_ended(bracket)

    b = copy.deepcopy(bracket)
    existing = get_participant(b, replacement.id)
    if existing is not None:
        if not existing.withdrawn:
            raise BracketStateError(
                f"Participant {replacement.id!r} is already competing; a substitute must "
                f"be a newcomer or a withdrawn participant returning."
            )
        incoming = existing
        incoming.withdrawn = False
    else:
        if not replacement.name:
            raise ValidationError(f"Participant {replacement.id!r} has an empty name.")
        if any(x.seed == replacement.seed for x in b.participants):
            raise BracketStateError(
                f"Seed {replacement.seed} is already taken; give the substitute an "
                f"unused seed (the departing participant keeps theirs)."
            )
        incoming = copy.deepcopy(replacement)
        b.participants.append(incoming)
        # They join the leaver's division: the roster is part of the board (every division
        # read-model resolves ids through it), and the leaver stays on it too — their
        # played record still belongs in that division's table.
        rosters = b.config.get("divisions")
        if rosters:
            for roster in rosters:
                if out_id in roster:
                    seed_of = {x.id: x.seed for x in b.participants}
                    roster.append(incoming.id)
                    roster.sort(key=lambda x: seed_of.get(x, 0))
                    break

    out = get_participant(b, out_id)
    assert out is not None  # checked above
    out.withdrawn = True

    touched: list[int] = []
    signals: list[UnwindSignal] = []
    for m in b.matches:
        if not _in(m, out_id) or m.status not in (MatchStatus.READY, MatchStatus.PENDING):
            continue
        if m.games:
            signals.append(
                UnwindSignal(m.id, {"substitution": "series_voided"}, tuple(m.games))
            )
            drop_games(b, m)
        if m.participant1_id == out_id:
            m.participant1_id = incoming.id
        else:
            m.participant2_id = incoming.id
        # The league schedule rides in metadata the library itself wrote (home/away ids);
        # keep it telling the truth about who plays. Caller metadata is not touched.
        for key in ("home_id", "away_id"):
            if m.metadata.get(key) == out_id:
                m.metadata[key] = incoming.id
        touched.append(m.id)

    record(
        b,
        "substitute",
        target=out_id,
        data={
            "in": incoming.id,
            "matches": touched,
            "reactivated": existing is not None,
        },
        audit=audit,
    )
    return b, signals
