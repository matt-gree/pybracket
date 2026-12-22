from __future__ import annotations

import copy
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..errors import (
    BracketStateError,
    InvalidResultError,
    MatchNotFoundError,
)
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import (
    PLAYED_RESULTS,
    REAL_RESULTS,
    STANDINGS_FORMATS,
    AdvancementType,
    BracketSide,
    BracketState,
    MatchStatus,
)
from ..models.game import Game
from ..models.match import Match
from ..models.participant import Participant
from ..models.points import PointsSystem

__all__ = [
    "UnwindSignal",
    "MatchResult",
    "report_result",
    "report_results",
    "report_game",
    "report_draw",
    "report_choice",
    "unwind_result",
    "unwind_game",
    "get_ready_matches",
    "is_complete",
    "get_winner",
    "get_participant",
    "get_match",
    "compute_occupant_counts",
    "settle_initial",
    "REAL_RESULTS",
    "PLAYED_RESULTS",
]

@dataclass
class UnwindSignal:
    match_id: int
    metadata: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------------------
# Indexing helpers
# --------------------------------------------------------------------------------------


def _index(bracket: Bracket) -> dict[int, Match]:
    return {m.id: m for m in bracket.matches}


def compute_occupant_counts(bracket: Bracket) -> dict[int, int]:
    """How many real participants will ever occupy each match (0, 1, or 2).

    A count of 1 means the match is a bye (its lone participant auto-advances); 0 means a
    phantom slot that exists only to keep the bracket a clean power of two.

    Counts follow from the structure and the players seated at generation, so reporting or
    unwinding results never changes them: an operation computes them once.
    """
    matches = _index(bracket)
    feeders = dict.fromkeys(matches, 0)
    for m in bracket.matches:
        for target in (m.next_winner_match_id, m.next_loser_match_id):
            if target is not None and target in feeders:
                feeders[target] += 1

    # Slots no feeder fills were seated at generation; the rest are added as feeders are counted.
    counts = {
        mid: max(0, 2 - n) if n else _filled_count(matches[mid]) for mid, n in feeders.items()
    }
    waiting = {mid: n for mid, n in feeders.items() if n}
    if not waiting:
        return counts
    ready = [mid for mid, n in feeders.items() if not n]
    while ready:  # every feeder of a match is counted before the match itself
        mid = ready.pop()
        m = matches[mid]
        count = counts[mid] = min(2, counts[mid])
        # A winner comes from any occupied match; a loser only from a real, two-player one.
        for target, delivers in ((m.next_winner_match_id, count >= 1),
                                 (m.next_loser_match_id, count >= 2)):
            if target is not None and target in waiting:
                counts[target] += delivers
                waiting[target] -= 1
                if not waiting[target]:
                    ready.append(target)
    return counts


# --------------------------------------------------------------------------------------
# Slot delivery + bye resolution
# --------------------------------------------------------------------------------------


def _place(match: Match, participant_id: Any) -> None:
    """Place a participant into the lowest-index empty slot of a match."""
    if match.participant1_id is None:
        match.participant1_id = participant_id
    elif match.participant2_id is None:
        match.participant2_id = participant_id


def _present_id(match: Match) -> Any | None:
    return match.participant1_id if match.participant1_id is not None else match.participant2_id


def _filled_count(match: Match) -> int:
    return (match.participant1_id is not None) + (match.participant2_id is not None)


def _resolve_byes_forward(
    bracket: Bracket,
    counts: dict[int, int],
    matches: dict[int, Match],
    start: list[int],
) -> list[int]:
    """Resolve any bye matches reachable from `start`, delivering their winners onward.

    Returns every match it looked at: `start`, plus the matches those byes delivered into.
    """
    queue: deque[int] = deque(start)
    reached: list[int] = []
    while queue:
        mid = queue.popleft()
        reached.append(mid)
        m = matches[mid]
        if m.status in (MatchStatus.COMPLETED, MatchStatus.BYE):
            continue
        if m.is_grand_final_reset:
            continue
        cnt = counts[mid]
        if cnt <= 1 and _filled_count(m) >= cnt and not (cnt == 1 and _filled_count(m) == 0):
            # Bye (cnt == 1, single participant present) or phantom (cnt == 0).
            winner = _present_id(m) if cnt == 1 else None
            m.winner_id = winner
            m.loser_id = None
            m.advancement_type = AdvancementType.BYE
            m.status = MatchStatus.BYE
            if winner is not None and m.next_winner_match_id is not None:
                target = matches[m.next_winner_match_id]
                _place(target, winner)
                queue.append(target.id)
    return reached


def _refresh_status(m: Match, counts: dict[int, int]) -> None:
    """Set an open match READY or PENDING from its slots; leave a settled one alone."""
    if m.status is not MatchStatus.PENDING and m.status is not MatchStatus.READY:
        return
    if m.is_grand_final_reset:
        return
    playable = _filled_count(m) == 2 and counts[m.id] >= 2
    m.status = MatchStatus.READY if playable else MatchStatus.PENDING


def _recompute_statuses(bracket: Bracket, counts: dict[int, int]) -> None:
    for m in bracket.matches:
        _refresh_status(m, counts)
    _refresh_state(bracket)


def _refresh_state(bracket: Bracket) -> None:
    if bracket.state is BracketState.DRAFT:
        return
    if is_complete(bracket):
        bracket.state = BracketState.COMPLETE
    else:
        bracket.state = BracketState.PUBLISHED


def settle_initial(bracket: Bracket) -> None:
    """Resolve construction-time byes and set initial statuses (in place)."""
    counts = compute_occupant_counts(bracket)
    matches = _index(bracket)
    _resolve_byes_forward(bracket, counts, matches, [m.id for m in bracket.matches])
    _recompute_statuses(bracket, counts)


def _has_format_hooks(bracket: Bracket) -> bool:
    return bracket.format == "gauntlet" and bool(bracket.config.get("opponent_choice"))


def _apply_format_hooks(bracket: Bracket) -> None:
    """Run format-specific post-processing (e.g. gauntlet opponent-choice frontiers)."""
    if _has_format_hooks(bracket):
        if bracket.config.get("style") == "dual" and bracket.config.get("choice_scope") == "round":
            from ..formats.gauntlet import refresh_gauntlet_round_choices

            refresh_gauntlet_round_choices(bracket)
        else:
            from ..formats.gauntlet import refresh_gauntlet_choices

            refresh_gauntlet_choices(bracket)


# --------------------------------------------------------------------------------------
# Public: report / unwind
# --------------------------------------------------------------------------------------


def get_match(bracket: Bracket, match_id: int) -> Match | None:
    for m in bracket.matches:
        if m.id == match_id:
            return m
    return None


def get_participant(bracket: Bracket, participant_id: Any) -> Participant | None:
    if participant_id is None:
        return None
    for p in bracket.participants:
        if p.id == participant_id:
            return p
    return None


def _require_match(bracket: Bracket, match_id: int) -> Match:
    m = get_match(bracket, match_id)
    if m is None:
        raise MatchNotFoundError(f"No match with id {match_id}.", match_id=match_id)
    return m


def _require_not_draft(bracket: Bracket) -> None:
    """A DRAFT bracket is still being configured; publish it before any play can happen."""
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError("Start the tournament before reporting results.")


def _grand_final_matches(bracket: Bracket) -> tuple[Match | None, Match | None]:
    gf = reset = None
    for m in bracket.matches:
        if m.bracket_side is BracketSide.GRAND_FINAL:
            if m.round_number == 1:
                gf = m
            elif m.round_number == 2:
                reset = m
    return gf, reset


def _loser_bracket_final(matches: dict[int, Match]) -> Match | None:
    for m in matches.values():
        if m.bracket_side is BracketSide.LOSERS and m.next_winner_match_id is not None:
            target = matches.get(m.next_winner_match_id)
            if target is not None and target.bracket_side is BracketSide.GRAND_FINAL:
                return m
    return None


class _Edit:
    """Steps applied in place to one private copy of a bracket, settled together at the end.

    Copying the bracket and re-deriving the whole board cost far more than changing one match, so
    an operation made of many steps (a withdrawal's forfeits, a batch of results) does those two
    once: build one ``_Edit`` on the copy, call ``report``/``draw``/``unwind`` per step, then
    ``finish``. Each step leaves the matches it reached up to date, so the next step sees them.
    """

    def __init__(self, b: Bracket) -> None:
        self.b = b  # already a copy: this class mutates it
        self.matches = _index(b)
        self.counts = compute_occupant_counts(b)

    def match(self, match_id: int) -> Match:
        m = self.matches.get(match_id)
        if m is None:
            raise MatchNotFoundError(f"No match with id {match_id}.", match_id=match_id)
        return m

    def _settle(self, reached: list[int]) -> None:
        for mid in _resolve_byes_forward(self.b, self.counts, self.matches, reached):
            _refresh_status(self.matches[mid], self.counts)
        if _has_format_hooks(self.b):
            # An opponent choice opens or closes with each result, and seats players itself.
            self.finish()
            self.counts = compute_occupant_counts(self.b)

    def finish(self) -> Bracket:
        _recompute_statuses(self.b, self.counts)
        _apply_format_hooks(self.b)
        return self.b

    def report(
        self,
        match_id: int,
        winner_id: Any,
        advancement_type: AdvancementType = AdvancementType.RESULT,
        metadata: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
    ) -> Match:
        """Validate and record one match-level result, and advance it."""
        if advancement_type not in REAL_RESULTS:
            raise InvalidResultError(
                "advancement_type must be RESULT, FORFEIT, or WALKOVER for report_result()."
            )
        m = self.match(match_id)
        _require_playable(m)
        _require_no_game_log(m)
        loser_id = _loser_to(m, winner_id)
        _attach(m, metadata, stats)
        self.decide(m, winner_id, loser_id, advancement_type)
        return m

    def decide(
        self, m: Match, winner_id: Any, loser_id: Any, advancement_type: AdvancementType
    ) -> None:
        """Mark an already-validated match COMPLETED and deliver its winner and loser onward."""
        m.winner_id = winner_id
        m.loser_id = loser_id
        m.advancement_type = advancement_type
        m.status = MatchStatus.COMPLETED

        reached: list[int] = []
        for target_id, pid in (
            (m.next_winner_match_id, winner_id),
            (m.next_loser_match_id, loser_id),
        ):
            if target_id is not None and pid is not None:
                _place(self.matches[target_id], pid)
                reached.append(target_id)
        if m.bracket_side is BracketSide.GRAND_FINAL and m.round_number == 1:
            self._settle_reset(m)
        self._settle(reached)

    def _settle_reset(self, first_set: Match) -> None:
        """The first grand-final set is decided: open the reset match, or close it."""
        _, reset = _grand_final_matches(self.b)
        if reset is None:
            return
        lb_final = _loser_bracket_final(self.matches)
        lb_winner = lb_final.winner_id if lb_final is not None else None
        reset_enabled = bool(self.b.config.get("grand_final_reset", True))
        if reset_enabled and lb_winner is not None and first_set.winner_id == lb_winner:
            # The loser-bracket finalist took the first set: play the reset.
            reset.participant1_id = first_set.participant1_id
            reset.participant2_id = first_set.participant2_id
            reset.status = MatchStatus.READY
        elif reset.status is MatchStatus.PENDING:
            # The winners-bracket finalist won outright (or the reset is disabled): the
            # reset match exists in the structure but is never required. It is not a bye —
            # no participant advances through it; it simply closes.
            reset.status = MatchStatus.NOT_NEEDED

    def draw(self, m: Match) -> None:
        """Mark a match a draw: it completes, and nobody advances."""
        m.winner_id = None
        m.loser_id = None
        m.advancement_type = AdvancementType.DRAW
        m.status = MatchStatus.COMPLETED
        self._settle([])

    def reopen(self, match_id: int) -> list[UnwindSignal]:
        """Reverse a decided match and everything resolved from it, leaving its own game log."""
        signals, visited = _unwind_match_cascade(self.b, match_id, self.matches)
        touched = set(visited)
        for mid in visited:
            m = self.matches[mid]
            touched.update(
                t for t in (m.next_winner_match_id, m.next_loser_match_id) if t is not None
            )
        # Re-resolve byes that may have been cleared, then the statuses that depended on them.
        for mid in touched:
            _refresh_status(self.matches[mid], self.counts)
        self._settle(list(visited))
        return signals

    def unwind(self, match_id: int) -> list[UnwindSignal]:
        """Clear a reported result with its series log, cascading downstream."""
        m = self.match(match_id)
        if m.advancement_type not in PLAYED_RESULTS:
            raise BracketStateError(f"Match {match_id} has no reported result to unwind.")
        signals = self.reopen(match_id)
        m.games.clear()
        m.stats = {}
        return signals


def _require_playable(m: Match, already: str = "is already completed; unwind_result() it first") -> None:
    """Raise unless a result can be reported on this match right now."""
    if m.status is MatchStatus.READY:
        return
    if m.status is MatchStatus.COMPLETED:
        raise BracketStateError(f"Match {m.id} {already}.")
    if m.status is MatchStatus.PENDING_CHOICE:
        raise BracketStateError(
            f"Match {m.id} is awaiting an opponent choice; call report_choice() first."
        )
    raise BracketStateError(f"Match {m.id} is not ready to be played (status: {m.status.value}).")


def _require_no_game_log(m: Match) -> None:
    if m.games:
        raise InvalidResultError(
            f"Match {m.id} has a per-game series log; report it via report_game()."
        )


def _loser_to(m: Match, winner_id: Any) -> Any:
    """The other side of the match, or raise if ``winner_id`` is not playing in it."""
    if winner_id is None or winner_id not in (m.participant1_id, m.participant2_id):
        raise InvalidResultError(
            f"winner_id {winner_id!r} is not a participant in match {m.id}."
        )
    return m.participant2_id if winner_id == m.participant1_id else m.participant1_id


def _attach(m: Match, metadata: dict[str, Any] | None, stats: dict[str, Any] | None) -> None:
    if metadata is not None:
        m.metadata = {**m.metadata, **metadata}
    if stats is not None:
        m.stats = _normalize_stats(stats, m.participant1_id, m.participant2_id)


def _normalize_stats(
    stats: dict[str, Any] | None,
    participant1_id: Any,
    participant2_id: Any,
) -> dict[str, dict[Any, float]]:
    """Coerce caller stats into the per-id ``{name: {participant_id: value}}`` shape.

    A 2-tuple/list value is sugar ordered ``(participant1, participant2)``; the general form is
    an explicit per-id dict (for non-1v1 matches later). Values are stored as floats.
    """
    if not stats:
        return {}
    out: dict[str, dict[Any, float]] = {}
    for name, contrib in stats.items():
        if isinstance(contrib, dict):
            out[name] = {pid: float(v) for pid, v in contrib.items()}
        else:
            first, second = contrib
            out[name] = {participant1_id: float(first), participant2_id: float(second)}
    return out


def _report_result_unrecorded(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    advancement_type: AdvancementType = AdvancementType.RESULT,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
) -> Bracket:
    """``report_result`` without the history entry — for callers that record their own act.

    The Swiss edit family re-reports a corrected result as one step of a larger operation the
    caller actually asked for (``edit_swiss_result`` with a policy). Recording ``report_result``
    there would claim an act nobody performed and bury the policy that did the interesting damage.
    Same split as ``_unwind_result_unguarded``, for the same reason.
    """
    _require_not_draft(bracket)
    edit = _Edit(copy.deepcopy(bracket))
    edit.report(match_id, winner_id, advancement_type, metadata, stats)
    return edit.finish()


def report_result(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    advancement_type: AdvancementType = AdvancementType.RESULT,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Report a match result directly, returning a new bracket with the result advanced.

    The match-level shortcut: records the decisive outcome with no per-game log. Optional
    ``stats`` are stored on ``Match.stats`` (same per-id shape as ``report_game``). To track
    each game of a best-of-N series, use ``report_game`` instead.

    ``metadata`` is scratch stored on the *match*; ``audit`` is who/when/why for the *act*, and
    lands in the bracket's history. See AUDIT_LOG_DESIGN.md.
    """
    b = _report_result_unrecorded(
        bracket, match_id, winner_id, advancement_type, metadata, stats
    )
    _record_result(b, _require_match(b, match_id), audit)
    return b


@dataclass(frozen=True)
class MatchResult:
    """One entry for :func:`report_results`: the arguments of one :func:`report_result` call."""

    match_id: int
    winner_id: Any
    advancement_type: AdvancementType = AdvancementType.RESULT
    metadata: dict[str, Any] | None = None
    stats: dict[str, Any] | None = None
    audit: Audit | None = None


def report_results(bracket: Bracket, results: Iterable[MatchResult]) -> Bracket:
    """Report many results at once, in order, returning a new bracket.

    The same bracket and history as calling :func:`report_result` for each, but the board is
    copied and settled once rather than once per result: for loading an event that was already
    played, or simulating one. A later result may be for a match an earlier one made ready. If any
    result is refused the call raises, and none of them are applied.
    """
    _require_not_draft(bracket)
    edit = _Edit(copy.deepcopy(bracket))
    for r in results:
        m = edit.report(r.match_id, r.winner_id, r.advancement_type, r.metadata, r.stats)
        _record_result(edit.b, m, r.audit)
    return edit.finish()


def _record_result(b: Bracket, m: Match, audit: Audit | None) -> None:
    assert m.advancement_type is not None  # just reported
    record(
        b,
        "report_result",
        target=m.id,
        data={
            "winner_id": m.winner_id,
            "loser_id": m.loser_id,
            "advancement_type": m.advancement_type.value,
        },
        audit=audit,
    )


def report_game(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    *,
    stats: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Report one game of a best-of-N series, returning a new bracket.

    Appends a game to the match's series log. When a side reaches the clinch count
    (``best_of // 2 + 1``), the match is settled and advanced exactly as ``report_result``
    would — the advancement is simply deferred until the series is decided. Until then the
    match stays READY for the next game.

    A ``play_all`` match (a fixed-length series, see :class:`~pybracket.Series`) ignores the
    clinch: it stays READY until all ``best_of`` games are in, then goes to whoever won more.
    The game being played is ``match.game_plan[len(match.games)]`` when a plan was set.
    """
    _require_not_draft(bracket)

    b = copy.deepcopy(bracket)
    m = _require_match(b, match_id)
    _require_playable(m, "series is already decided; unwind it first")
    loser_id = _loser_to(m, winner_id)
    m.games.append(
        Game(
            number=len(m.games) + 1,
            winner_id=winner_id,
            loser_id=loser_id,
            stats=_normalize_stats(stats, m.participant1_id, m.participant2_id),
            metadata=dict(metadata) if metadata else {},
        )
    )

    w1, w2 = m.series_score
    clinch = m.best_of // 2 + 1
    clinched = not m.play_all and (w1 >= clinch or w2 >= clinch)
    if clinched or (len(m.games) >= m.best_of and w1 != w2):
        # A best-of series ends at the clinch; a play-all series only after its last game.
        series_winner = m.participant1_id if w1 > w2 else m.participant2_id
        series_loser = (
            m.participant2_id if series_winner == m.participant1_id else m.participant1_id
        )
        edit = _Edit(b)
        edit.decide(m, series_winner, series_loser, AdvancementType.RESULT)
        edit.finish()
    elif len(m.games) >= m.best_of:
        # The series ended level (an even length). A standings match with draws enabled is a
        # match draw; otherwise the series must produce a winner (an odd length, or a decider).
        if not _draws_allowed(b):
            raise InvalidResultError(
                f"Match {match_id} series is level after {m.best_of} games and draws are not "
                "enabled; use an odd best_of or enable draws."
            )
        edit = _Edit(b)
        edit.draw(m)
        edit.finish()
    record(
        b,
        "report_game",
        target=match_id,
        data={"game_number": len(m.games), "winner_id": winner_id, "decided": m.winner_id},
        audit=audit,
    )
    return b


def _draws_allowed(bracket: Bracket) -> bool:
    """Draws are valid only for standings formats, and only when enabled in config."""
    if bracket.format not in STANDINGS_FORMATS:
        return False
    ps = bracket.config.get("points_system")
    if isinstance(ps, PointsSystem):
        return ps.draws_allowed
    if isinstance(ps, dict):
        return bool(ps.get("draws_allowed", True))
    return bool(bracket.config.get("draws_allowed", False))


def report_draw(
    bracket: Bracket,
    match_id: int,
    *,
    stats: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Report a match as a draw (no winner), returning a new bracket.

    Valid only for standings formats with draws enabled (a ``PointsSystem(draws_allowed=True)``
    or ``config["draws_allowed"]``). Nobody advances on a draw, so the match simply completes;
    both participants gain a draw in the standings.
    """
    _require_not_draft(bracket)
    if not _draws_allowed(bracket):
        raise InvalidResultError(
            "Draws are not enabled: set a PointsSystem(draws_allowed=True) or "
            "config['draws_allowed']=True on a standings-format bracket."
        )

    edit = _Edit(copy.deepcopy(bracket))
    m = edit.match(match_id)
    _require_playable(m)
    _require_no_game_log(m)
    if m.participant1_id is None or m.participant2_id is None:
        raise InvalidResultError(f"Match {match_id} needs two participants to draw.")
    _attach(m, metadata, stats)
    edit.draw(m)
    b = edit.finish()
    record(b, "report_draw", target=match_id, audit=audit)
    return b


def report_choice(
    bracket: Bracket,
    match_id: int,
    chosen_opponent_id: Any,
) -> Bracket:
    """Resolve a gauntlet opponent choice, making the match READY."""
    _require_not_draft(bracket)
    b = copy.deepcopy(bracket)
    m = _require_match(b, match_id)
    if m.status is not MatchStatus.PENDING_CHOICE:
        raise BracketStateError(f"Match {match_id} is not awaiting an opponent choice.")

    pool = m.metadata.get("choice_pool", [])
    if chosen_opponent_id not in pool:
        raise InvalidResultError(
            f"{chosen_opponent_id!r} is not an available opponent for match {match_id}."
        )

    if m.metadata.get("gauntlet_role") == "chooser":
        _resolve_dual_gauntlet_choice(b, m, chosen_opponent_id)
        return b

    # Generic case: the chooser occupies one slot; fill the other with the chosen opponent.
    _place(m, chosen_opponent_id)
    m.status = MatchStatus.READY
    for other in b.matches:
        if other.id != m.id and other.status is MatchStatus.PENDING_CHOICE:
            remaining = [
                pid for pid in other.metadata.get("choice_pool", []) if pid != chosen_opponent_id
            ]
            other.metadata = {**other.metadata, "choice_pool": remaining}
    return b


def _resolve_dual_gauntlet_choice(b: Bracket, chooser: Match, chosen: Any) -> None:
    """Seed 1 picks a survivor; if it is not the default, swap the two semifinals' survivors."""
    matches = _index(b)
    other = matches[chooser.metadata["choice_other_match"]]
    default_survivor = chooser.participant2_id
    other_survivor = other.participant2_id

    if chosen != default_survivor:
        chooser.participant2_id = other_survivor
        other.participant2_id = default_survivor
        # Keep sub-bracket feeder pointers consistent so a later unwind clears the right slot.
        for src in b.matches:
            if src.next_winner_match_id == chooser.id and src.winner_id == default_survivor:
                src.next_winner_match_id = other.id
            elif src.next_winner_match_id == other.id and src.winner_id == other_survivor:
                src.next_winner_match_id = chooser.id

    chooser.metadata = {
        k: v for k, v in chooser.metadata.items() if k != "choice_pool"
    }
    chooser.metadata["choice_made"] = True
    other.metadata = {**other.metadata, "choice_made": True}
    chooser.status = MatchStatus.READY
    other.status = MatchStatus.READY


def _unwind_match_cascade(
    b: Bracket,
    entry_id: int,
    matches: dict[int, Match],
) -> tuple[list[UnwindSignal], set[int]]:
    """Reverse a completed match's advancement and cascade into downstream completed matches.

    Clears the winner/loser/advancement (and re-opens grand-final resets) for the entry match
    and every downstream match that had been resolved from it. Downstream matches also have
    their series logs wiped (their results are invalidated). The entry match's own ``games`` are
    left untouched for the caller: ``unwind_result`` clears them entirely, ``unwind_game`` pops
    only the last. Returns the unwind signals and the set of visited match ids.
    """
    signals: list[UnwindSignal] = []
    _, reset = _grand_final_matches(b)
    queue: deque[int] = deque([entry_id])
    visited: set[int] = set()

    while queue:
        mid = queue.popleft()
        if mid in visited:
            continue
        visited.add(mid)
        cur = matches[mid]

        # Clear placed participants downstream and cascade into completed matches.
        downstream: list[tuple[int | None, Any]] = [
            (cur.next_winner_match_id, cur.winner_id),
            (cur.next_loser_match_id, cur.loser_id),
        ]
        # Grand final first set feeds the reset match specially. Empty the reset from its *own*
        # slots, not from this match's: by the time the cascade dequeues the first set, an
        # upstream feeder has usually already cleared its participants, and reading them here
        # would leave a live reset standing over a pending first set.
        if cur.bracket_side is BracketSide.GRAND_FINAL and cur.round_number == 1 and reset is not None:
            for value in (reset.participant1_id, reset.participant2_id):
                if value is not None:
                    downstream.append((reset.id, value))

        for target_id, value in downstream:
            if target_id is None or value is None:
                continue
            target = matches[target_id]
            cleared = False
            if target.participant1_id == value:
                target.participant1_id = None
                cleared = True
            elif target.participant2_id == value:
                target.participant2_id = None
                cleared = True
            if cleared and target.status in (MatchStatus.COMPLETED, MatchStatus.BYE):
                queue.append(target_id)
            elif cleared and target.games and not target.is_grand_final_reset:
                # A series under way downstream loses a player, so the games already logged
                # were played by someone who no longer belongs in this match. They go, and the
                # caller hears about it the same way as for a cleared result.
                signals.append(UnwindSignal(match_id=target.id, metadata=dict(target.metadata)))
                target.games.clear()
                target.stats = {}
            elif cleared and target.is_grand_final_reset:
                target.status = MatchStatus.PENDING
                target.winner_id = None
                target.loser_id = None
                target.advancement_type = None
                target.games.clear()
                target.stats = {}

        # Unwinding the grand final's first set re-opens a reset that had settled to
        # NOT_NEEDED (no participants were ever placed there, so nothing was "cleared").
        if (
            cur.bracket_side is BracketSide.GRAND_FINAL
            and cur.round_number == 1
            and reset is not None
            and reset.status is MatchStatus.NOT_NEEDED
        ):
            reset.status = MatchStatus.PENDING

        if cur.advancement_type in REAL_RESULTS or cur.advancement_type is AdvancementType.DRAW:
            signals.append(UnwindSignal(match_id=cur.id, metadata=dict(cur.metadata)))

        # Clear this match's own result.
        cur.winner_id = None
        cur.loser_id = None
        cur.advancement_type = None
        if cur.status in (MatchStatus.COMPLETED, MatchStatus.BYE):
            # Only a match that still holds both players is ready. This matters for the reset,
            # which _recompute_statuses deliberately skips: a reset emptied by this cascade must
            # not be left READY with no one in it.
            cur.status = MatchStatus.READY if _filled_count(cur) == 2 else MatchStatus.PENDING
        # Downstream matches lose their series too; the entry match's games are the caller's.
        if cur.id != entry_id:
            cur.games.clear()
            cur.stats = {}

    return signals, visited


_SWISS_REMEDY = (
    "Use unwind_swiss_result() (or edit_swiss_result() to correct it outright) with a "
    "SwissEditPolicy saying what should happen to those rounds."
)

_SWISS_GAME_REMEDY = (
    "Popping this game un-decides the match. Use unwind_swiss_game() with a SwissEditPolicy "
    "saying what should happen to those rounds."
)


def _guard_stale_swiss(bracket: Bracket, match_id: int, remedy: str = _SWISS_REMEDY) -> None:
    """Refuse a bare unwind that would strand later Swiss rounds on stale standings.

    Swiss matches carry no next-match pointers, so the unwind cascade cannot reach the rounds a
    result actually influences: later rounds were *paired* from the standings this result feeds.
    Clearing it silently would leave those pairings in place with no signal that they no longer
    match the standings. There is no single right repair, so the caller must pick one — see
    :class:`~pybracket.SwissEditPolicy`. ``remedy`` lets a wrapping API name its own way to pass
    that choice in.
    """
    if bracket.format != "swiss":
        return
    m = _require_match(bracket, match_id)
    later = sorted({x.round_number for x in bracket.matches if x.round_number > m.round_number})
    if not later:
        return
    listed = ", ".join(str(r) for r in later)
    raise BracketStateError(
        f"Match {match_id} is in Swiss round {m.round_number}, but round(s) {listed} are already "
        f"paired from standings this result feeds. {remedy}"
    )


def unwind_result(
    bracket: Bracket,
    match_id: int,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Clear a result (and its whole series log) and cascade downstream.

    Raises for a Swiss match with later rounds already paired: that correction needs a
    :class:`~pybracket.SwissEditPolicy`, so use ``unwind_swiss_result``/``edit_swiss_result``.
    """
    _require_not_draft(bracket)
    _guard_stale_swiss(bracket, match_id)
    b, signals = _unwind_result_unguarded(bracket, match_id)
    # One event, not one per cleared match: the cascade is a consequence of a single decision by
    # a single person, so it belongs in the event's data rather than spread across events.
    record(
        b,
        "unwind_result",
        target=match_id,
        data={"cascaded": [s.match_id for s in signals if s.match_id != match_id]},
        audit=audit,
    )
    return b, signals


def _unwind_result_unguarded(
    bracket: Bracket,
    match_id: int,
) -> tuple[Bracket, list[UnwindSignal]]:
    """``unwind_result`` without the Swiss staleness guard (the Swiss edit path applies its own
    policy to the later rounds afterwards)."""
    _require_not_draft(bracket)
    edit = _Edit(copy.deepcopy(bracket))
    signals = edit.unwind(match_id)
    return edit.finish(), signals


def unwind_game(
    bracket: Bracket,
    match_id: int,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Remove the last game of a series, returning the new bracket and any unwind signals.

    A mid-series correction simply drops the last game and the match stays READY for replay
    (no signals). If the removed game was the one that clinched (and advanced) the match, the
    advancement is reversed downstream — as ``unwind_result`` would — and the match re-opens
    with its earlier games intact.

    Popping a *clinching* game in a Swiss series un-decides the match, so it raises for the same
    reason ``unwind_result`` does when later rounds are already paired; use
    ``unwind_swiss_game``. A mid-series pop decides nothing and is always allowed.
    """
    _require_not_draft(bracket)
    b, signals = _unwind_game_unguarded(bracket, match_id, guard_swiss=True)
    record(
        b,
        "unwind_game",
        target=match_id,
        data={"cascaded": [s.match_id for s in signals if s.match_id != match_id]},
        audit=audit,
    )
    return b, signals


def _unwind_game_unguarded(
    bracket: Bracket,
    match_id: int,
    guard_swiss: bool = False,
) -> tuple[Bracket, list[UnwindSignal]]:
    _require_not_draft(bracket)
    b = copy.deepcopy(bracket)
    m = _require_match(b, match_id)
    if not m.games:
        raise BracketStateError(f"Match {match_id} has no game to unwind.")

    if m.status is MatchStatus.COMPLETED:
        if guard_swiss:
            _guard_stale_swiss(bracket, match_id, _SWISS_GAME_REMEDY)
        edit = _Edit(b)
        signals = edit.reopen(match_id)
        m.games.pop()
        return edit.finish(), signals

    # Mid-series correction: drop the last game; the match remains READY for the next.
    m.games.pop()
    return b, []


# --------------------------------------------------------------------------------------
# Public: queries
# --------------------------------------------------------------------------------------


def get_ready_matches(bracket: Bracket) -> list[Match]:
    """Matches that can be played right now: both participants known and status READY."""
    ready: list[Match] = []
    for m in bracket.matches:
        if (
            m.status is MatchStatus.READY
            and m.participant1_id is not None
            and m.participant2_id is not None
        ):
            ready.append(m)
    return ready


def is_complete(bracket: Bracket) -> bool:
    """True when no match remains to be played."""
    if bracket.format == "swiss":
        target = int(bracket.config.get("rounds", 0))
        generated = max((m.round_number for m in bracket.matches), default=0)
        if generated < target:
            return False
    for m in bracket.matches:
        if m.is_grand_final_reset:
            # The reset only counts if it was activated (READY) and not yet completed.
            if m.status is MatchStatus.READY:
                return False
            continue
        if m.status in (MatchStatus.READY, MatchStatus.PENDING, MatchStatus.PENDING_CHOICE):
            return False
    return True


def get_winner(bracket: Bracket) -> Participant | None:
    """The overall tournament winner, or None if not yet decided."""
    if not is_complete(bracket):
        return None
    if bracket.config.get("truncated_to"):
        return None  # a truncated qualifier bracket has co-survivors, no single champion
    if bracket.format in STANDINGS_FORMATS:
        from ..tiebreakers.standings import get_standings

        standings = get_standings(bracket)
        if standings:
            return get_participant(bracket, standings[0].participant_id)
        return None
    gf, reset = _grand_final_matches(bracket)
    if gf is not None:
        decider = reset if (reset is not None and reset.status is MatchStatus.COMPLETED) else gf
        if decider.winner_id is not None:
            return get_participant(bracket, decider.winner_id)
    # Single elimination / gauntlet: winner of the last winners-side match.
    final = _overall_final(bracket)
    if final is not None and final.winner_id is not None:
        return get_participant(bracket, final.winner_id)
    return None


def _overall_final(bracket: Bracket) -> Match | None:
    """The match whose winner is the champion (excludes consolation/third-place matches)."""
    candidates = [
        m
        for m in bracket.matches
        if m.next_winner_match_id is None
        and m.bracket_side in (BracketSide.WINNERS, BracketSide.GRAND_FINAL)
        and not m.metadata.get("consolation")
    ]
    if not candidates:
        return None
    # The true final is the highest-round winners/grand-final match.
    return max(candidates, key=lambda m: (m.bracket_side is BracketSide.GRAND_FINAL, m.round_number))
