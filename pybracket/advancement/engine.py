from __future__ import annotations

import copy
from collections import deque
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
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
from ..models.series import as_label, plan_after, series_for, series_over
from .queries import get_match, get_ready_matches, grand_final_matches, is_complete

__all__ = [
    "UnwindSignal",
    "MatchResult",
    "report_result",
    "report_results",
    "report_game",
    "report_draw",
    "report_double_forfeit",
    "report_choice",
    "unwind_result",
    "unwind_game",
    "edit_result",
    "edit_game",
    "end_series",
    "resume_series",
    "guard_ended",
    "compute_occupant_counts",
    "settle_initial",
    "open_for_play",
    "fill_seats",
    "CONCEDED",
    "concede_ready",
    "draws_allowed",
    "REAL_RESULTS",
    "PLAYED_RESULTS",
]

CONCEDED = "conceded"
"""Metadata key on a match forfeited because a withdrawn player reached it, not by a report."""


@dataclass
class UnwindSignal:
    """A result an operation cleared, so the caller can scrub or re-match what was behind it."""

    match_id: int
    metadata: dict[str, Any] = field(default_factory=dict)  # the match's own
    games: tuple[Game, ...] = ()  # the series games that went with it, each with its metadata


# --------------------------------------------------------------------------------------
# Indexing helpers
# --------------------------------------------------------------------------------------


def _index(bracket: Bracket) -> dict[int, Match]:
    return {m.id: m for m in bracket.matches}


def compute_occupant_counts(bracket: Bracket, *, as_built: bool = False) -> dict[int, int]:
    """How many real participants will ever occupy each match (0, 1, or 2).

    A count of 1 means the match is a bye (its lone participant auto-advances); 0 means a
    phantom slot that exists only to keep the bracket a clean power of two.

    Counts follow from the structure and the players seated at generation, so an operation
    computes them once. Only a double forfeit changes them, because nobody comes out of it
    (``as_built`` leaves that out).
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
        if m.advancement_type is AdvancementType.DOUBLE_FORFEIT and not as_built:
            count = 0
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


def _awaiting(bracket: Bracket) -> Collection[Any]:
    """Placeholders for players who haven't qualified yet (see ``draft_phase(early=True)``)."""
    ids: list[Any] = bracket.config.get("awaiting", [])
    return ids


def _refresh_status(m: Match, counts: dict[int, int], awaiting: Collection[Any]) -> None:
    """Set an open match READY or PENDING from its slots; leave a settled one alone."""
    if m.status is not MatchStatus.PENDING and m.status is not MatchStatus.READY:
        return
    if m.is_grand_final_reset:
        return
    playable = _filled_count(m) == 2 and counts[m.id] >= 2
    if awaiting and (m.participant1_id in awaiting or m.participant2_id in awaiting):
        playable = False
    m.status = MatchStatus.READY if playable else MatchStatus.PENDING


def recompute_statuses(bracket: Bracket, counts: dict[int, int]) -> None:
    awaiting = _awaiting(bracket)
    for m in bracket.matches:
        _refresh_status(m, counts, awaiting)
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
    recompute_statuses(bracket, counts)


def open_for_play(bracket: Bracket) -> None:
    """Turn a built DRAFT into a live board (in place): the one way any bracket is published.

    Settling alone would open a gauntlet semifinal before the top seed has chosen an opponent, so
    the format's own frontier is set up here too.
    """
    bracket.state = BracketState.PUBLISHED
    settle_initial(bracket)
    _apply_format_hooks(bracket)
    concede_ready(bracket)


def concede_ready(bracket: Bracket) -> None:
    """Forfeit every match that is ready but has a withdrawn player in it (in place)."""
    if bracket.format in STANDINGS_FORMATS or not any(p.withdrawn for p in bracket.participants):
        return
    edit = Edit(bracket)
    edit.arrive([m.id for m in bracket.matches])
    edit.finish()


def fill_seats(
    bracket: Bracket, arrived: dict[Any, Participant], *, audit: Audit | None = None
) -> None:
    """Swap placeholders for the players who earned their seats (in place)."""
    if not arrived:
        return
    ids = {uid: p.id for uid, p in arrived.items()}
    for i, p in enumerate(bracket.participants):
        if p.id in arrived:
            real = arrived[p.id]
            bracket.participants[i] = replace(real, seed=p.seed, stats=dict(real.stats))
    for m in bracket.matches:
        m.participant1_id = ids.get(m.participant1_id, m.participant1_id)
        m.participant2_id = ids.get(m.participant2_id, m.participant2_id)
        m.winner_id = ids.get(m.winner_id, m.winner_id)  # a bye they already had
        for key in ("home_id", "away_id"):
            if m.metadata.get(key) in ids:
                m.metadata[key] = ids[m.metadata[key]]
    if divisions := bracket.config.get("divisions"):
        bracket.config["divisions"] = [[ids.get(pid, pid) for pid in d] for d in divisions]
    left = [uid for uid in bracket.config["awaiting"] if uid not in ids]
    if left:
        bracket.config["awaiting"] = left
    else:
        del bracket.config["awaiting"]
    settle_initial(bracket)
    if bracket.state is not BracketState.DRAFT:
        concede_ready(bracket)
    record(bracket, "fill_seats", data={"seated": [[uid, pid] for uid, pid in ids.items()]},
           audit=audit)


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


def _require_match(bracket: Bracket, match_id: int) -> Match:
    m = get_match(bracket, match_id)
    if m is None:
        raise _no_match(bracket, match_id)
    return m


def _no_match(bracket: Bracket, match_id: Any) -> MatchNotFoundError:
    ready = [str(m.id) for m in get_ready_matches(bracket)[:8]]
    hint = f" Ready to play now: {', '.join(ready)}." if ready else ""
    return MatchNotFoundError(f"No match with id {match_id}.{hint}", match_id=match_id)


def _require_not_draft(bracket: Bracket) -> None:
    """A DRAFT bracket is still being configured; publish it before any play can happen."""
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError("Start the tournament before reporting results.")


def guard_ended(bracket: Bracket, match_id: int | None = None) -> None:
    """Refuse to play on, or change an outcome, in a bracket that was ended early.

    The matches it left open are closed, so there is nothing for a new outcome to flow into. A
    tiebreak match feeds nothing, and can be added after the end, so it is let through.
    """
    if "ended" in bracket.config:
        m = None if match_id is None else get_match(bracket, match_id)
        if m is not None and m.tiebreak_set is not None:
            return
        raise BracketStateError(
            "This bracket was ended early. Call resume_bracket() first (resume_phase() for a "
            "tournament's bracket), then end it again."
        )


def _require_live(bracket: Bracket, match_id: int | None = None) -> None:
    _require_not_draft(bracket)
    guard_ended(bracket, match_id)


def _loser_bracket_final(matches: dict[int, Match]) -> Match | None:
    for m in matches.values():
        if m.bracket_side is BracketSide.LOSERS and m.next_winner_match_id is not None:
            target = matches.get(m.next_winner_match_id)
            if target is not None and target.bracket_side is BracketSide.GRAND_FINAL:
                return m
    return None


class Edit:
    """Steps applied in place to one private copy of a bracket, settled together at the end.

    Copying the bracket and re-deriving the whole board cost far more than changing one match, so
    an operation made of many steps (a withdrawal's forfeits, a batch of results) does those two
    once: build one ``Edit`` on the copy, call ``report``/``draw``/``unwind`` per step, then
    ``finish``. Each step leaves the matches it reached up to date, so the next step sees them.
    """

    def __init__(self, b: Bracket) -> None:
        self.b = b  # already a copy: this class mutates it
        self.matches = _index(b)
        self.counts = compute_occupant_counts(b)
        self.draws = draws_allowed(b)
        self.awaiting = _awaiting(b)
        # In an elimination, whoever has withdrawn forfeits each match they turn up in.
        table = b.format in STANDINGS_FORMATS
        self.gone = set() if table else {p.id for p in b.participants if p.withdrawn}

    def match(self, match_id: int) -> Match:
        m = self.matches.get(match_id)
        if m is None:
            raise _no_match(self.b, match_id)
        return m

    def arrive(self, match_ids: Iterable[int]) -> None:
        """Forfeit any of these matches that a withdrawn player has reached."""
        for mid in match_ids if self.gone else ():
            m = self.matches[mid]
            here = [p for p in (m.participant1_id, m.participant2_id) if p not in self.gone]
            if m.status is not MatchStatus.READY or len(here) == 2:
                continue
            m.metadata = {**m.metadata, CONCEDED: True}
            if here:
                self.decide(m, here[0], _loser_to(m, here[0]), AdvancementType.FORFEIT)
            else:
                self.forfeit_both(m)

    def _settle(self, start: list[int]) -> list[int]:
        """Pass byes on from these matches and refresh every one reached, which are returned."""
        reached = _resolve_byes_forward(self.b, self.counts, self.matches, start)
        for mid in reached:
            m = self.matches[mid]
            _refresh_status(m, self.counts, self.awaiting)
            if m.status is MatchStatus.BYE and m.bracket_side is BracketSide.GRAND_FINAL:
                self._settle_reset(m)  # nobody came through the other side to play
        if _has_format_hooks(self.b):
            # An opponent choice opens or closes with each result, and seats players itself.
            self.finish()
            self.counts = compute_occupant_counts(self.b)
            reached = [m.id for m in self.b.matches]
        return reached

    def finish(self) -> Bracket:
        recompute_statuses(self.b, self.counts)
        if "ended" not in self.b.config:  # its opponent choices are closed with the rest
            _apply_format_hooks(self.b)
        return self.b

    def report(
        self,
        match_id: int,
        winner_id: Any,
        advancement_type: AdvancementType | str = AdvancementType.RESULT,
        metadata: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
        decided_in: str | None = None,
    ) -> Match:
        """Validate and record one match-level result, and advance it."""
        advancement_type = AdvancementType.coerce(advancement_type)
        if advancement_type not in REAL_RESULTS:
            raise InvalidResultError(
                "advancement_type must be RESULT, FORFEIT, or WALKOVER for report_result()."
            )
        m = self.match(match_id)
        _require_playable(m, self.matches)
        _require_no_game_log(m)
        loser_id = _loser_to(m, winner_id)
        _attach(m, metadata, stats, decided_in)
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
            _, reset = grand_final_matches(self.b)
            if reset is not None:
                reached.append(reset.id)
        self.arrive(self._settle(reached))

    def seat(self, match_id: int, participant_id: Any) -> list[UnwindSignal]:
        """Put a newcomer in a bye's empty slot. The signals name play that would be lost by it."""
        _place(self.matches[match_id], participant_id)
        return self.reopen(match_id, seated=True)

    def forfeit_both(self, m: Match) -> None:
        """Mark an already-validated match lost by both sides. Nobody comes out of it, so in an
        elimination whoever they would have met has a bye."""
        m.winner_id = None
        m.loser_id = None
        m.advancement_type = AdvancementType.DOUBLE_FORFEIT
        m.status = MatchStatus.COMPLETED
        if m.bracket_side is BracketSide.GRAND_FINAL and m.round_number == 1:
            self._settle_reset(m)
        self.counts = compute_occupant_counts(self.b)
        self.arrive(self._settle([] if self.b.format in STANDINGS_FORMATS else list(self.matches)))

    def report_double_forfeit(self, match_id: int, metadata: dict[str, Any] | None = None) -> Match:
        """Validate and record a match neither side turned up for. Games already logged stay."""
        m = self.match(match_id)
        _require_playable(m, self.matches)
        _attach(m, metadata, None)
        self.forfeit_both(m)
        return m

    def _settle_reset(self, first_set: Match) -> None:
        """The first grand-final set is decided: open the reset match, or close it."""
        _, reset = grand_final_matches(self.b)
        if reset is None:
            return
        lb_final = _loser_bracket_final(self.matches)
        lb_winner = lb_final.winner_id if lb_final is not None else None
        reset_enabled = bool(self.b.config.get("grand_final_reset", True))
        played = first_set.loser_id is not None  # not a bye: there was somebody to beat
        if reset_enabled and played and lb_winner is not None and first_set.winner_id == lb_winner:
            # The loser-bracket finalist took the first set: play the reset.
            reset.participant1_id = first_set.participant1_id
            reset.participant2_id = first_set.participant2_id
            reset.status = MatchStatus.READY
        elif reset.status is MatchStatus.PENDING:
            # The winners-bracket finalist won outright (or the reset is disabled): the
            # reset match exists in the structure but is never required. It is not a bye —
            # no participant advances through it; it simply closes.
            reset.status = MatchStatus.NOT_NEEDED

    def game(
        self,
        m: Match,
        winner_id: Any,
        stats: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        mode: Any | None = None,
        decided_in: str | None = None,
    ) -> None:
        """Log one game of a series, and settle the match if that game decided it."""
        _require_playable(m, self.matches, "series is already decided; unwind it first")
        loser_id = _loser_to(m, winner_id)
        if mode is not None:
            _play_mode(self.b, m, len(m.games), mode)
        m.games.append(
            Game(
                number=len(m.games) + 1,
                winner_id=winner_id,
                loser_id=loser_id,
                stats=_normalize_stats(stats, m.participant1_id, m.participant2_id),
                metadata=dict(metadata) if metadata else {},
                decided_in=decided_in or None,
            )
        )
        self._settle_series(m)

    def _settle_series(self, m: Match) -> None:
        """Settle the match if the games logged decide its series."""
        if series_over(m, self.draws):
            self.settle_on_score(m)

    def settle_on_score(self, m: Match, kind: AdvancementType = AdvancementType.RESULT) -> None:
        """Give the match to whoever leads its series; a level one is a draw."""
        ahead = _leader(m)
        if ahead is None and not self.draws:
            raise InvalidResultError(
                f"Match {m.id} series is level after {len(m.games)} games and draws are not "
                "enabled; use an odd best_of or enable draws."
            )
        if ahead is None:
            self.draw(m)
        else:
            self.decide(m, ahead, _loser_to(m, ahead), kind)

    def end_series(
        self,
        match_id: int,
        winner_id: Any | None = None,
        advancement_type: AdvancementType | str = AdvancementType.RESULT,
        metadata: dict[str, Any] | None = None,
    ) -> Match:
        """Settle a series that is stopping short, keeping its games."""
        kind = AdvancementType.coerce(advancement_type)
        if kind not in REAL_RESULTS:
            raise InvalidResultError("advancement_type must be RESULT, FORFEIT, or WALKOVER.")
        m = self.match(match_id)
        _require_playable(m, self.matches, "is already settled")
        if not m.games:
            raise BracketStateError(
                f"Match {match_id} has no games to settle it on. Report it with report_result(), "
                'as a "forfeit" if one side is gone.'
            )
        if winner_id is not None:
            loser_id = _loser_to(m, winner_id)
        elif _leader(m) is None and not self.draws:
            raise InvalidResultError(
                f"Match {match_id} is level at {m.series_score[0]}-{m.series_score[1]}: pass "
                "winner_id, or play one more game."
            )
        _attach(m, metadata, None)
        if winner_id is not None:
            self.decide(m, winner_id, loser_id, kind)
        else:
            self.settle_on_score(m, kind)
        return m

    def report_draw(
        self,
        match_id: int,
        metadata: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
    ) -> Match:
        """Validate and record one match-level draw."""
        if not self.draws:
            raise InvalidResultError(
                "Draws are not enabled: set a PointsSystem(draws_allowed=True) or "
                "config['draws_allowed']=True on a standings-format bracket."
            )
        m = self.match(match_id)
        if m.tiebreak_set is not None:
            raise InvalidResultError(f"Match {match_id} is a tiebreak, so somebody has to win it.")
        _require_playable(m, self.matches)
        _require_no_game_log(m)
        if m.participant1_id is None or m.participant2_id is None:
            raise InvalidResultError(f"Match {match_id} needs two participants to draw.")
        _attach(m, metadata, stats)
        self.draw(m)
        return m

    def draw(self, m: Match) -> None:
        """Mark a match a draw: it completes, and nobody advances."""
        m.winner_id = None
        m.loser_id = None
        m.advancement_type = AdvancementType.DRAW
        m.status = MatchStatus.COMPLETED
        self._settle([])

    def reopen(self, match_id: int, *, seated: bool = False) -> list[UnwindSignal]:
        """Reverse a decided match and everything resolved from it, leaving its own game log.

        ``seated`` says somebody was just put in it, so it now sends on more players than before.
        """
        double = AdvancementType.DOUBLE_FORFEIT
        recount = seated or any(m.advancement_type is double for m in self.b.matches)
        signals, visited = _unwind_match_cascade(self.b, match_id, self.matches)
        while recount:
            # A match that had been a bye for want of an opponent will get one after all.
            before, self.counts = self.counts, compute_occupant_counts(self.b)
            fuller = [
                m.id for m in self.b.matches
                if m.status is MatchStatus.BYE and self.counts[m.id] > before[m.id]
            ]
            recount = bool(fuller)
            for mid in fuller:
                more, also = _unwind_match_cascade(self.b, mid, self.matches)
                signals += more
                visited |= also
        touched = set(visited)
        for mid in visited:
            m = self.matches[mid]
            touched.update(
                t for t in (m.next_winner_match_id, m.next_loser_match_id) if t is not None
            )
        # Re-resolve byes that may have been cleared, then the statuses that depended on them.
        for mid in touched:
            _refresh_status(self.matches[mid], self.counts, self.awaiting)
        self._settle(list(visited))
        return signals

    def unwind(self, match_id: int) -> list[UnwindSignal]:
        """Clear a reported result with its series log, cascading downstream."""
        m = self.match(match_id)
        if m.advancement_type not in PLAYED_RESULTS:
            raise BracketStateError(f"Match {match_id} has no reported result to unwind.")
        signals = self.reopen(match_id)
        _own(signals, match_id).games = tuple(m.games)
        drop_games(self.b, m)
        m.stats, m.decided_in = {}, None
        return signals

    def edit(
        self,
        match_id: int,
        winner_id: Any | None,
        advancement_type: AdvancementType | str | None = None,
        metadata: dict[str, Any] | None = None,
        stats: dict[str, Any] | None = None,
        decided_in: str | None = None,
    ) -> list[UnwindSignal]:
        """Correct a match-level result. Only a different outcome reaches the matches after it."""
        m = self.match(match_id)
        if m.advancement_type not in PLAYED_RESULTS:
            raise BracketStateError(f"Match {match_id} has no reported result to edit.")
        if winner_id is not None:
            _loser_to(m, winner_id)
        both_out = advancement_type is not None and (
            AdvancementType.coerce(advancement_type) is AdvancementType.DOUBLE_FORFEIT
        )
        if both_out and winner_id is not None:
            raise InvalidResultError("A double forfeit has no winner, so pass winner_id=None.")
        was_both_out = m.advancement_type is AdvancementType.DOUBLE_FORFEIT
        changed = winner_id != m.winner_id or both_out != was_both_out
        given = (stats, advancement_type, decided_in)
        if m.games and (changed or any(x is not None for x in given)):
            raise InvalidResultError(
                f"Match {match_id} was reported game by game; correct the game with edit_game()."
            )
        if not changed:
            if advancement_type is not None and not both_out:
                kind = AdvancementType.coerce(advancement_type)
                if winner_id is None or kind not in REAL_RESULTS:
                    raise InvalidResultError(
                        "advancement_type must be RESULT, FORFEIT, or WALKOVER, and needs a winner."
                    )
                m.advancement_type = kind
            _attach(m, metadata, stats, decided_in)
            return []
        guard_ended(self.b, match_id)
        guard_stale_swiss(self.b, match_id)
        signals = self.unwind(match_id)
        if both_out:
            self.report_double_forfeit(match_id, metadata)
        elif winner_id is None:
            self.report_draw(match_id, metadata, stats)
        else:
            self.report(
                match_id, winner_id, advancement_type or AdvancementType.RESULT, metadata, stats,
                decided_in,
            )
        return signals

    def edit_game(
        self,
        match_id: int,
        number: int,
        winner_id: Any,
        stats: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        mode: Any | None = None,
        decided_in: str | None = None,
    ) -> list[UnwindSignal]:
        """Correct one logged game. Only a different match outcome reaches the matches after it."""
        m = self.match(match_id)
        if not 1 <= number <= len(m.games):
            raise BracketStateError(
                f"Match {match_id} has no game {number} to edit; it has {len(m.games)} logged."
            )
        game = m.games[number - 1]
        loser_id = _loser_to(m, winner_id)
        ended_early, led = _ended_early(m, self.draws), _leader(m)
        if winner_id != game.winner_id:
            game.winner_id, game.loser_id = winner_id, loser_id
            game.stats, game.decided_in = {}, None
        if stats is not None:
            game.stats = _normalize_stats(stats, m.participant1_id, m.participant2_id)
        if metadata is not None:
            game.metadata = {**game.metadata, **metadata}
        if decided_in is not None:
            game.decided_in = decided_in or None
        if mode is not None:
            _play_mode(self.b, m, number - 1, mode)

        # The corrected series may have been over sooner, so the games after that never counted.
        signals: list[UnwindSignal] = []
        logged, m.games = m.games, []
        while len(m.games) < len(logged) and not series_over(m, self.draws):
            m.games.append(logged[len(m.games)])
        keep = len(m.games)
        if surplus := tuple(logged[keep:]):
            signals.append(UnwindSignal(match_id, dict(m.metadata), surplus))
            m.games = logged
            drop_games(self.b, m, keep)

        if m.status is not MatchStatus.COMPLETED:
            guard_ended(self.b, match_id)
            self._settle_series(m)
            return signals
        ahead, over = _leader(m), series_over(m, self.draws)
        if ended_early and not over:
            # It still stops where it stopped. It follows the score, unless it was given to
            # someone other than the leader: a ruling the score doesn't undo.
            if ahead == led or m.winner_id != led or m.advancement_type is AdvancementType.DOUBLE_FORFEIT:
                return signals
        elif over and ahead == m.winner_id:
            return signals
        guard_ended(self.b, match_id)
        guard_stale_swiss(self.b, match_id, _SWISS_GAME_REMEDY)
        kind = m.advancement_type
        signals += [s for s in self.reopen(match_id) if s.match_id != match_id]
        if ended_early and not over and (ahead is not None or self.draws):
            self.settle_on_score(m, kind if kind in REAL_RESULTS else AdvancementType.RESULT)
        else:
            self._settle_series(m)
        return signals


def _leader(m: Match) -> Any | None:
    """Who has won more of the games logged, or None when the series is level."""
    w1, w2 = m.series_score
    return None if w1 == w2 else m.participant1_id if w1 > w2 else m.participant2_id


def _ended_early(m: Match, draws: bool) -> bool:
    """Whether a series was settled by :func:`end_series` rather than by its games."""
    return bool(m.games) and m.status is MatchStatus.COMPLETED and not series_over(m, draws)


def drop_games(b: Bracket, m: Match, keep: int = 0) -> None:
    """Remove a match's games after the first ``keep``, and put their modes back in the plan."""
    del m.games[keep:]
    if m.game_plan:
        m.game_plan = plan_after(_planned_order(b, m), m.game_plan[:keep])


def _planned_order(b: Bracket, m: Match) -> Sequence[Any]:
    """The match's modes in the order first planned, whatever order they are being played in."""
    series = series_for(b.config, m)
    if series is not None:
        planned, now = series.games, m.game_plan[: m.best_of]  # a deciding game is not planned
        if len(planned) == len(now) == len(plan_after(planned, now)):  # the same modes
            return planned
    return m.game_plan  # written onto the match by hand


def _own(signals: list[UnwindSignal], match_id: int) -> UnwindSignal:
    return next(s for s in signals if s.match_id == match_id)


def _play_mode(b: Bracket, m: Match, index: int, mode: Any) -> None:
    """Make ``mode`` the one played in game ``index + 1``, taking it from the modes still left."""
    mode = as_label(mode)
    if m.game_plan and index >= m.best_of:
        m.game_plan[index:] = [mode]  # the game that decides a level series can be any mode
        return
    if not m.game_plan:
        raise InvalidResultError(
            f"Match {m.id} has no planned modes; set them with set_best_of(b, Series(3, games=...))."
        )
    if index < len(m.game_plan) and m.game_plan[index] == mode:
        return
    left = m.game_plan[len(m.games) :]
    if mode not in left:
        still = ", ".join(repr(x) for x in left) or "none"
        raise InvalidResultError(f"Match {m.id} has no {mode!r} game left to play; left: {still}.")
    now = m.game_plan[: len(m.games)]
    now[index : index + 1] = [mode]
    m.game_plan = plan_after(_planned_order(b, m), now)


def _require_playable(
    m: Match,
    matches: dict[int, Match],
    already: str = "is already completed; unwind_result() it first",
) -> None:
    """Raise unless a result can be reported on this match right now."""
    if m.status is MatchStatus.READY:
        return
    if m.status is MatchStatus.COMPLETED:
        raise BracketStateError(f"Match {m.id} {already}.")
    if m.status is MatchStatus.PENDING_CHOICE:
        raise BracketStateError(
            f"Match {m.id} is awaiting an opponent choice; call report_choice() first."
        )
    waiting = [
        str(x.id)
        for x in matches.values()
        if m.id in (x.next_winner_match_id, x.next_loser_match_id)
        and x.status in (MatchStatus.PENDING, MatchStatus.READY, MatchStatus.PENDING_CHOICE)
    ]
    why = f"; it is waiting on match {' and match '.join(waiting)}" if waiting else ""
    raise BracketStateError(
        f"Match {m.id} is not ready to be played (status: {m.status.value}){why}."
    )


def _require_no_game_log(m: Match) -> None:
    if m.games:
        raise InvalidResultError(
            f"Match {m.id} has a per-game series log; report it via report_game(), or settle it "
            "where it stands with end_series()."
        )


def _loser_to(m: Match, winner_id: Any) -> Any:
    """The other side of the match, or raise if ``winner_id`` is not playing in it."""
    if winner_id is None or winner_id not in (m.participant1_id, m.participant2_id):
        raise InvalidResultError(
            f"winner_id {winner_id!r} is not a participant in match {m.id}, which is "
            f"{m.participant1_id!r} vs {m.participant2_id!r}. Pass the winner's participant id."
        )
    return m.participant2_id if winner_id == m.participant1_id else m.participant1_id


def _attach(
    m: Match,
    metadata: dict[str, Any] | None,
    stats: dict[str, Any] | None,
    decided_in: str | None = None,
) -> None:
    if metadata is not None:
        m.metadata = {**m.metadata, **metadata}
    if stats is not None:
        m.stats = _normalize_stats(stats, m.participant1_id, m.participant2_id)
    if decided_in is not None:
        m.decided_in = decided_in or None  # an empty label takes the old one off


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


def report_result_unrecorded(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    advancement_type: AdvancementType | str = AdvancementType.RESULT,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    decided_in: str | None = None,
) -> Bracket:
    """``report_result`` without the history entry — for callers that record their own act.

    The Swiss edit family re-reports a corrected result as one step of a larger operation the
    caller actually asked for (``edit_swiss_result`` with a policy). Recording ``report_result``
    there would claim an act nobody performed and bury the policy that did the interesting damage.
    Same split as ``unwind_result_unguarded``, for the same reason.
    """
    _require_live(bracket, match_id)
    edit = Edit(copy.deepcopy(bracket))
    edit.report(match_id, winner_id, advancement_type, metadata, stats, decided_in)
    return edit.finish()


def report_result(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    advancement_type: AdvancementType | str = AdvancementType.RESULT,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    audit: Audit | None = None,
    *,
    decided_in: str | None = None,
) -> Bracket:
    """Report a match result directly, returning a new bracket with the result advanced.

    The match-level shortcut: records the decisive outcome with no per-game log. Optional
    ``stats`` are stored on ``Match.stats`` (same per-id shape as ``report_game``). To track
    each game of a best-of-N series, use ``report_game`` instead.

    ``decided_in`` is how it was won, in your own words (``"extra innings"``). Every table counts
    them, and a :class:`~pybracket.PointsSystem` can score them differently.

    ``metadata`` is scratch stored on the *match*; ``audit`` is who/when/why for the *act*, and
    lands in the bracket's history. See AUDIT_LOG_DESIGN.md.
    """
    b = report_result_unrecorded(
        bracket, match_id, winner_id, advancement_type, metadata, stats, decided_in
    )
    record_result(b, _require_match(b, match_id), audit)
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
    decided_in: str | None = None


def report_results(bracket: Bracket, results: Iterable[MatchResult]) -> Bracket:
    """Report many results at once, in order, returning a new bracket.

    The same bracket and history as calling :func:`report_result` for each, but the board is
    copied and settled once rather than once per result: for loading an event that was already
    played, or simulating one. A later result may be for a match an earlier one made ready. If any
    result is refused the call raises, and none of them are applied.
    """
    _require_not_draft(bracket)
    edit = Edit(copy.deepcopy(bracket))
    for r in results:
        guard_ended(edit.b, r.match_id)
        m = edit.report(
            r.match_id, r.winner_id, r.advancement_type, r.metadata, r.stats, r.decided_in
        )
        record_result(edit.b, m, r.audit)
    return edit.finish()


def record_result(b: Bracket, m: Match, audit: Audit | None = None) -> None:
    assert m.advancement_type is not None  # just reported
    record(
        b,
        "report_result",
        target=m.id,
        data={
            "winner_id": m.winner_id,
            "loser_id": m.loser_id,
            "advancement_type": m.advancement_type.value,
            **_how(m.decided_in),
        },
        audit=audit,
    )


def _how(decided_in: str | None) -> dict[str, str]:
    return {} if decided_in is None else {"decided_in": decided_in}


def report_game(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    *,
    stats: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    mode: Any | None = None,
    decided_in: str | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Report one game of a best-of-N series, returning a new bracket.

    Appends a game to the match's series log. When a side reaches the clinch count
    (``best_of // 2 + 1``), the match is settled and advanced exactly as ``report_result``
    would — the advancement is simply deferred until the series is decided. Until then the
    match stays READY for the next game.

    A ``play_all`` match (a fixed-length series, see :class:`~pybracket.Series`) ignores the
    clinch: it stays READY until all ``best_of`` games are in, then goes to whoever won more.

    Where the series has planned modes (``Series(3, games=("stars_off", "stars_on", ...))``) the
    game counts as the next one in ``match.modes_left``. Pass ``mode`` when they played another:
    it is marked off, the rest keep their order, and a mode with no game left raises. The deciding
    game of a level ``play_all`` series has no planned mode, so any is accepted.

    ``decided_in`` is how this game was won (``"extra innings"``). The one that settles the match
    says how the match was decided, as in :func:`report_result`.
    """
    _require_live(bracket, match_id)

    edit = Edit(copy.deepcopy(bracket))
    m = edit.match(match_id)
    edit.game(m, winner_id, stats, metadata, mode, decided_in)
    b = edit.finish()
    record_game(b, m, winner_id, audit)
    return b


def edit_result(
    bracket: Bracket,
    match_id: int,
    winner_id: Any | None,
    advancement_type: AdvancementType | str | None = None,
    metadata: dict[str, Any] | None = None,
    stats: dict[str, Any] | None = None,
    *,
    decided_in: str | None = None,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Correct a reported result, clearing later matches only if the outcome changes.

    Fixing the score or the game behind a result whose winner was right leaves everything played
    since in place, and returns no signals::

        b, _ = pb.edit_result(b, 1, winner_id=4, stats={"runs": (9, 2)}, metadata={"game_id": 88})

    A different winner does what ``unwind_result`` then ``report_result`` would, as one act, and
    the signals name every result it cleared. ``winner_id=None`` is a draw, where draws are
    enabled. The bracket passed in is untouched, so a preview is this call with the result thrown
    away.

    ``stats`` replace the old ones, which are dropped anyway if the winner changes, and
    ``metadata`` keys are merged in. ``advancement_type`` is kept unless given, and is ``RESULT``
    for a new winner. ``decided_in`` works like ``stats``, and ``""`` takes a label off. A series reported game by game is corrected with :func:`edit_game`. In a
    Swiss event with later rounds paired, a changed outcome needs ``edit_swiss_result``; without
    one, the pairings already made stand.
    """
    _require_not_draft(bracket)
    edit = Edit(copy.deepcopy(bracket))
    signals = edit.edit(match_id, winner_id, advancement_type, metadata, stats, decided_in)
    b, m = edit.finish(), edit.match(match_id)
    assert m.advancement_type is not None  # still has a result
    record(
        b,
        "edit_result",
        target=match_id,
        data={
            "winner_id": m.winner_id,
            "loser_id": m.loser_id,
            "advancement_type": m.advancement_type.value,
            **_how(m.decided_in),
            "cascaded": [s.match_id for s in signals if s.match_id != match_id],
        },
        audit=audit,
    )
    return b, signals


def edit_game(
    bracket: Bracket,
    match_id: int,
    game_number: int,
    winner_id: Any,
    *,
    stats: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    mode: Any | None = None,
    decided_in: str | None = None,
    audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]:
    """Correct one game of a series, clearing later matches only if the match's outcome changes.

    ``stats``, ``metadata`` and ``decided_in`` work as in :func:`edit_result`, on the game. ``mode`` swaps in one
    of ``match.modes_left`` for the mode the game was recorded as.

    A new winner may leave the series undecided, which reopens the match with its games intact, or
    decide it sooner, which drops the games after that. Dropped games come back in a signal for
    this match, along with one for each later result cleared.
    """
    _require_not_draft(bracket)
    edit = Edit(copy.deepcopy(bracket))
    signals = edit.edit_game(match_id, game_number, winner_id, stats, metadata, mode, decided_in)
    b = edit.finish()
    record(
        b,
        "edit_game",
        target=match_id,
        data={
            "game_number": game_number,
            "winner_id": winner_id,
            "decided": edit.match(match_id).winner_id,
            "cascaded": [s.match_id for s in signals if s.match_id != match_id],
        },
        audit=audit,
    )
    return b, signals


def end_series(
    bracket: Bracket,
    match_id: int,
    winner_id: Any | None = None,
    *,
    advancement_type: AdvancementType | str = AdvancementType.RESULT,
    metadata: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Settle a series that won't be finished, keeping the games played.

    For a night cut short: a nine-game series stopped at 5-2 goes to whoever leads. Pass
    ``winner_id`` to give it to someone else, or when it is level (without one, a level series is
    a draw where draws are enabled, and refused where they are not). ``advancement_type="forfeit"``
    says one side left.

    :func:`resume_series` undoes it. A series with no games yet has nothing to settle it on: use
    ``report_result``.
    """
    _require_live(bracket, match_id)
    edit = Edit(copy.deepcopy(bracket))
    m = edit.end_series(match_id, winner_id, advancement_type, metadata)
    b = edit.finish()
    assert m.advancement_type is not None  # just settled
    record(
        b,
        "end_series",
        target=match_id,
        data={
            "winner_id": m.winner_id,
            "loser_id": m.loser_id,
            "advancement_type": m.advancement_type.value,
            "score": list(m.series_score),
        },
        audit=audit,
    )
    return b


def resume_series(
    bracket: Bracket, match_id: int, *, audit: Audit | None = None
) -> tuple[Bracket, list[UnwindSignal]]:
    """Undo :func:`end_series`: the match is ready for its next game, with the ones it has kept.

    Later matches played on the strength of it are cleared, each with a signal.
    """
    _require_live(bracket, match_id)
    edit = Edit(copy.deepcopy(bracket))
    if not _ended_early(edit.match(match_id), edit.draws):
        raise BracketStateError(f"Match {match_id} was not ended early, so it can't be resumed.")
    guard_stale_swiss(bracket, match_id)
    signals = [s for s in edit.reopen(match_id) if s.match_id != match_id]
    b = edit.finish()
    record(
        b,
        "resume_series",
        target=match_id,
        data={"cascaded": [s.match_id for s in signals]},
        audit=audit,
    )
    return b, signals


def record_game(b: Bracket, m: Match, winner_id: Any, audit: Audit | None = None) -> None:
    record(
        b,
        "report_game",
        target=m.id,
        data={
            "game_number": len(m.games), "winner_id": winner_id, "decided": m.winner_id,
            **_how(m.games[-1].decided_in),
        },
        audit=audit,
    )


def draws_allowed(bracket: Bracket) -> bool:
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
    _require_live(bracket, match_id)
    edit = Edit(copy.deepcopy(bracket))
    edit.report_draw(match_id, metadata, stats)
    b = edit.finish()
    record(b, "report_draw", target=match_id, audit=audit)
    return b


def report_double_forfeit(
    bracket: Bracket,
    match_id: int,
    *,
    metadata: dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Report that neither side turned up, returning a new bracket.

    In a table it is a loss for both. In an elimination both are out, even from the winners side
    of a double elimination, and whoever they would have met next has a bye. ``unwind_result`` and
    ``edit_result`` correct it like any other result.
    """
    _require_live(bracket, match_id)
    edit = Edit(copy.deepcopy(bracket))
    edit.report_double_forfeit(match_id, metadata)
    b = edit.finish()
    record(b, "report_double_forfeit", target=match_id, audit=audit)
    return b


def report_choice(
    bracket: Bracket,
    match_id: int,
    chosen_opponent_id: Any,
    *,
    audit: Audit | None = None,
) -> Bracket:
    """Resolve a gauntlet opponent choice, making the match READY.

    The opponents on offer are in the match's ``metadata["choice_pool"]``.
    """
    _require_live(bracket)
    b = copy.deepcopy(bracket)
    m = _require_match(b, match_id)
    if m.status is not MatchStatus.PENDING_CHOICE:
        raise BracketStateError(f"Match {match_id} is not awaiting an opponent choice.")

    pool = m.metadata.get("choice_pool", [])
    if chosen_opponent_id not in pool:
        raise InvalidResultError(
            f"{chosen_opponent_id!r} is not an available opponent for match {match_id}; "
            f"choose from {pool!r}."
        )

    resolve_choice(b, m, chosen_opponent_id)
    concede_ready(b)
    record_choice(b, m, chosen_opponent_id, audit)
    return b


def record_choice(b: Bracket, m: Match, opponent_id: Any, audit: Audit | None = None) -> None:
    record(b, "report_choice", target=m.id, data={"opponent_id": opponent_id}, audit=audit)


def resolve_choice(b: Bracket, m: Match, chosen_opponent_id: Any) -> None:
    """Seat an opponent already checked to be on offer (in place)."""
    if m.metadata.get("gauntlet_role") == "chooser":
        _resolve_dual_gauntlet_choice(b, m, chosen_opponent_id)
        return

    # Generic case: the chooser occupies one slot; fill the other with the chosen opponent.
    _place(m, chosen_opponent_id)
    m.status = MatchStatus.READY
    for other in b.matches:
        if other.id != m.id and other.status is MatchStatus.PENDING_CHOICE:
            remaining = [
                pid for pid in other.metadata.get("choice_pool", []) if pid != chosen_opponent_id
            ]
            other.metadata = {**other.metadata, "choice_pool": remaining}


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
    _, reset = grand_final_matches(b)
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
                signals.append(
                    UnwindSignal(target.id, dict(target.metadata), tuple(target.games))
                )
                drop_games(b, target)
                target.stats, target.decided_in = {}, None
            elif cleared and target.is_grand_final_reset:
                target.status = MatchStatus.PENDING
                target.winner_id = None
                target.loser_id = None
                target.advancement_type = None
                if target.games:
                    signals.append(
                        UnwindSignal(target.id, dict(target.metadata), tuple(target.games))
                    )
                    drop_games(b, target)
                target.stats, target.decided_in = {}, None

        # Unwinding the grand final's first set re-opens a reset that had settled to
        # NOT_NEEDED (no participants were ever placed there, so nothing was "cleared").
        if (
            cur.bracket_side is BracketSide.GRAND_FINAL
            and cur.round_number == 1
            and reset is not None
            and reset.status is MatchStatus.NOT_NEEDED
        ):
            reset.status = MatchStatus.PENDING

        if cur.advancement_type in PLAYED_RESULTS:
            # The entry match's games are the caller's to keep or drop, so to report as well.
            lost = tuple(cur.games) if cur.id != entry_id else ()
            signals.append(UnwindSignal(cur.id, dict(cur.metadata), lost))

        # Clear this match's own result.
        cur.winner_id = None
        cur.loser_id = None
        cur.advancement_type = None
        if CONCEDED in cur.metadata:
            cur.metadata = {k: v for k, v in cur.metadata.items() if k != CONCEDED}
        if cur.status in (MatchStatus.COMPLETED, MatchStatus.BYE):
            # Only a match that still holds both players is ready. This matters for the reset,
            # which recompute_statuses deliberately skips: a reset emptied by this cascade must
            # not be left READY with no one in it.
            cur.status = MatchStatus.READY if _filled_count(cur) == 2 else MatchStatus.PENDING
        # Downstream matches lose their series too; the entry match's games are the caller's.
        if cur.id != entry_id:
            drop_games(b, cur)
            cur.stats, cur.decided_in = {}, None

    return signals, visited


_SWISS_REMEDY = (
    "Use unwind_swiss_result() (or edit_swiss_result() to correct it outright) with a "
    "SwissEditPolicy saying what should happen to those rounds."
)

_SWISS_GAME_REMEDY = (
    "Popping this game un-decides the match. Use unwind_swiss_game() with a SwissEditPolicy "
    "saying what should happen to those rounds."
)


def guard_stale_swiss(bracket: Bracket, match_id: int, remedy: str = _SWISS_REMEDY) -> None:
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
    _require_live(bracket, match_id)
    guard_stale_swiss(bracket, match_id)
    b, signals = unwind_result_unguarded(bracket, match_id)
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


def unwind_result_unguarded(
    bracket: Bracket,
    match_id: int,
) -> tuple[Bracket, list[UnwindSignal]]:
    """``unwind_result`` without the Swiss staleness guard (the Swiss edit path applies its own
    policy to the later rounds afterwards)."""
    _require_live(bracket, match_id)
    edit = Edit(copy.deepcopy(bracket))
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
    _require_live(bracket, match_id)
    b, signals = unwind_game_unguarded(bracket, match_id, guard_swiss=True)
    record(
        b,
        "unwind_game",
        target=match_id,
        data={"cascaded": [s.match_id for s in signals if s.match_id != match_id]},
        audit=audit,
    )
    return b, signals


def unwind_game_unguarded(
    bracket: Bracket,
    match_id: int,
    guard_swiss: bool = False,
) -> tuple[Bracket, list[UnwindSignal]]:
    _require_live(bracket, match_id)
    b = copy.deepcopy(bracket)
    m = _require_match(b, match_id)
    if not m.games:
        raise BracketStateError(f"Match {match_id} has no game to unwind.")

    if m.status is MatchStatus.COMPLETED:
        if guard_swiss:
            guard_stale_swiss(bracket, match_id, _SWISS_GAME_REMEDY)
        edit = Edit(b)
        signals = edit.reopen(match_id)
        _own(signals, match_id).games = (m.games[-1],)
        drop_games(b, m, len(m.games) - 1)
        return edit.finish(), signals

    # Mid-series correction: drop the last game; the match remains READY for the next.
    drop_games(b, m, len(m.games) - 1)
    return b, []
