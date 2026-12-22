"""Read-only questions about a bracket. Nothing here changes one."""

from __future__ import annotations

from typing import Any

from ..models.bracket import Bracket
from ..models.enums import STANDINGS_FORMATS, BracketSide, MatchStatus
from ..models.match import Match
from ..models.participant import Participant

__all__ = [
    "get_match",
    "get_participant",
    "get_ready_matches",
    "is_complete",
    "get_winner",
    "grand_final_matches",
]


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


def grand_final_matches(bracket: Bracket) -> tuple[Match | None, Match | None]:
    gf = reset = None
    for m in bracket.matches:
        if m.bracket_side is BracketSide.GRAND_FINAL:
            if m.round_number == 1:
                gf = m
            elif m.round_number == 2:
                reset = m
    return gf, reset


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
    gf, reset = grand_final_matches(bracket)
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
