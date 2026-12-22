from __future__ import annotations

from itertools import groupby
from typing import Any

from ..models.bracket import Bracket
from ..models.enums import STANDINGS_FORMATS, BracketSide, MatchStatus
from ..models.match import Match
from ..models.placement import Placement
from ..naming.round_names import ordinal
from .queries import get_winner

__all__ = ["get_placements"]

_STAGE_OFFSET = {
    BracketSide.WINNERS: 0,
    BracketSide.LOSERS: 1000,
    BracketSide.GRAND_FINAL: 2000,
}


def _stage_value(m: Match) -> int:
    return _STAGE_OFFSET[m.bracket_side] + m.round_number


def _add_eliminated(
    placements: list[Placement],
    out: list[tuple[int, Any, int]],
    position: int,
    seed_of: dict[Any, int],
    bracket: Bracket,
) -> None:
    """Append the players knocked out, from ``position`` down, given as
    ``(stage, participant id, match id)``.

    A later stage places higher. Everyone out at the same stage shares a "Top N" label, in seed
    order.
    """
    round_name = {mid: r.name for r in reversed(bracket.rounds) for mid in r.match_ids}
    ranked = sorted(out, key=lambda t: (-t[0], seed_of.get(t[1], 0)))
    for _, tied in groupby(ranked, key=lambda t: t[0]):
        group = list(tied)
        label = ordinal(position) if len(group) == 1 else f"Top {position + len(group) - 1}"
        for _, pid, match_id in group:
            placements.append(
                Placement(
                    participant_id=pid,
                    position=position,
                    position_label=label,
                    eliminated_in=round_name.get(match_id, ""),
                )
            )
            position += 1


def get_placements(bracket: Bracket) -> list[Placement]:
    """Final placements computed from bracket structure (only meaningful once complete)."""
    if bracket.format in STANDINGS_FORMATS:
        return _standings_placements(bracket)
    if bracket.config.get("truncated_to"):
        if bracket.format == "double_elim":
            return _truncated_de_placements(bracket)
        return _truncated_placements(bracket)
    return _elimination_placements(bracket)


def _truncated_de_placements(bracket: Bracket) -> list[Placement]:
    """Placements for a truncated double-elim qualifier bracket. The co-survivors are the winners
    of the terminal (no-onward-advance) matches: winners-bracket survivors (no losses) outrank
    losers-bracket survivors (one loss), seed-ordered within each tier, all labelled "Top N".
    Everyone else is ranked by the losers-bracket round they were eliminated in (later = better)."""
    survivors_n = int(bracket.config["truncated_to"])
    seed_of = {p.id: p.seed for p in bracket.participants}

    def terminal_winners(side: BracketSide) -> list[Any]:
        return sorted(
            (
                m.winner_id
                for m in bracket.matches
                if m.bracket_side is side
                and m.next_winner_match_id is None
                and m.winner_id is not None
            ),
            key=lambda pid: seed_of.get(pid, 0),
        )

    survivors = terminal_winners(BracketSide.WINNERS) + terminal_winners(BracketSide.LOSERS)
    placements: list[Placement] = [
        Placement(
            participant_id=pid,
            position=pos,
            position_label=f"Top {survivors_n}",
            eliminated_in="",
        )
        for pos, pid in enumerate(survivors, start=1)
    ]

    # Every non-survivor was eliminated by losing a losers-bracket match.
    survivor_set = set(survivors)
    losers = [
        (m.round_number, m.loser_id, m.id)
        for m in bracket.matches
        if m.bracket_side is BracketSide.LOSERS
        and m.status is MatchStatus.COMPLETED
        and m.loser_id is not None
        and m.loser_id not in survivor_set
    ]
    _add_eliminated(placements, losers, survivors_n + 1, seed_of, bracket)
    return placements


def _truncated_placements(bracket: Bracket) -> list[Placement]:
    """Placements for a truncated single-elim qualifier bracket: the winners of the last played
    round are co-survivors at the top (ranked among themselves by seed), and everyone else is
    placed by the round in which they lost."""
    survivors_n = int(bracket.config["truncated_to"])
    seed_of = {p.id: p.seed for p in bracket.participants}
    played = [
        m
        for m in bracket.matches
        if m.status is MatchStatus.COMPLETED and not m.metadata.get("consolation")
    ]
    last_round = max((m.round_number for m in played), default=0)

    survivors = [
        m.winner_id
        for m in played
        if m.round_number == last_round and m.winner_id is not None
    ]
    survivors.sort(key=lambda pid: seed_of.get(pid, 0))
    placements: list[Placement] = [
        Placement(
            participant_id=pid,
            position=pos,
            position_label=f"Top {survivors_n}",
            eliminated_in="",
        )
        for pos, pid in enumerate(survivors, start=1)
    ]

    # Losers ranked by the round they exited in (later round = better placement).
    losers = [(m.round_number, m.loser_id, m.id) for m in played if m.loser_id is not None]
    _add_eliminated(placements, losers, survivors_n + 1, seed_of, bracket)
    return placements


def _standings_placements(bracket: Bracket) -> list[Placement]:
    from ..tiebreakers.standings import get_standings

    standings = get_standings(bracket)
    final_round = bracket.rounds[-1].name if bracket.rounds else ""
    placements: list[Placement] = []
    for s in standings:
        placements.append(
            Placement(
                participant_id=s.participant_id,
                position=s.rank,
                position_label=ordinal(s.rank),
                eliminated_in="" if s.rank == 1 else final_round,
            )
        )
    return placements


def _elimination_placements(bracket: Bracket) -> list[Placement]:
    champion = get_winner(bracket)
    champion_id = champion.id if champion is not None else None

    # Each participant's last contested (non-consolation) completed match.
    last_match: dict[Any, Match] = {}
    consolation: Match | None = None
    for m in bracket.matches:
        if m.metadata.get("consolation"):
            if m.status is MatchStatus.COMPLETED:
                consolation = m
            continue
        if m.status is not MatchStatus.COMPLETED:
            continue
        for pid in (m.participant1_id, m.participant2_id):
            if pid is None:
                continue
            prev = last_match.get(pid)
            if prev is None or _stage_value(m) > _stage_value(prev):
                last_match[pid] = m

    placements: list[Placement] = []
    if champion_id is not None:
        placements.append(
            Placement(
                participant_id=champion_id,
                position=1,
                position_label="1st",
                eliminated_in="",
            )
        )

    seed_of = {p.id: p.seed for p in bracket.participants}
    eliminated = [
        (_stage_value(m), pid, m.id) for pid, m in last_match.items() if pid != champion_id
    ]
    _add_eliminated(placements, eliminated, 2, seed_of, bracket)

    if consolation is not None and consolation.winner_id is not None:
        _apply_consolation(placements, consolation)

    return placements


def _apply_consolation(placements: list[Placement], consolation: Match) -> None:
    winner = consolation.winner_id
    loser = consolation.loser_id
    for p in placements:
        if p.participant_id == winner:
            p.position = 3
            p.position_label = "3rd"
            p.eliminated_in = "Third Place Match"
        elif p.participant_id == loser:
            p.position = 4
            p.position_label = "4th"
            p.eliminated_in = "Third Place Match"
