from __future__ import annotations

from itertools import groupby
from typing import Any

from ..models.bracket import Bracket
from ..models.enums import STANDINGS_FORMATS, AdvancementType, BracketSide, MatchStatus
from ..models.match import Match
from ..models.placement import Placement
from ..naming.round_names import ordinal
from .queries import get_winner, is_complete

__all__ = ["get_placements", "unsettled_matches", "still_in"]

_STAGE_OFFSET = {
    BracketSide.WINNERS: 0,
    BracketSide.LOSERS: 1000,
    BracketSide.GRAND_FINAL: 2000,
}


def _stage_value(m: Match) -> int:
    return _STAGE_OFFSET[m.bracket_side] + m.round_number


def _both_out(bracket: Bracket) -> list[tuple[int, Any, int]]:
    """Everyone who went out in a double forfeit, as ``(stage, participant id, match id)``.

    From the winners side of a double elimination, both place where its loser would have landed.
    """
    by_id = {m.id: m for m in bracket.matches}
    return [
        (_stage_value(by_id.get(m.next_loser_match_id or 0, m)), pid, m.id)
        for m in bracket.matches
        if m.advancement_type is AdvancementType.DOUBLE_FORFEIT and not m.metadata.get("consolation")
        for pid in _players(m)
    ]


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


def unsettled_matches(bracket: Bracket) -> list[Match]:
    """The matches nobody has won, whether still to play or closed when the bracket was ended.

    Third-place matches are left out: nobody in one can still win.
    """
    return [
        m
        for m in bracket.matches
        if m.status not in (MatchStatus.COMPLETED, MatchStatus.BYE)
        and not m.metadata.get("consolation")
    ]


def _players(m: Match) -> list[Any]:
    return [pid for pid in (m.participant1_id, m.participant2_id) if pid is not None]


def still_in(bracket: Bracket) -> list[Any]:
    """Who could still win an elimination, whoever got furthest first.

    Unbeaten players in a double elimination come before those with a loss, and seed breaks ties.
    """
    order = {BracketSide.LOSERS: 0, BracketSide.WINNERS: 1000, BracketSide.GRAND_FINAL: 2000}
    out: set[Any] = set()
    reached: dict[Any, int] = {}
    third_place = {m.id for m in bracket.matches if m.metadata.get("consolation")}
    for m in bracket.matches:
        if m.id in third_place:
            continue
        if m.winner_id is not None:
            stage = order[m.bracket_side] + m.round_number + 1  # through to the next round
            reached[m.winner_id] = max(stage, reached.get(m.winner_id, 0))
        if m.loser_id is not None and m.next_loser_match_id in (None, *third_place):
            out.add(m.loser_id)
        if m.advancement_type is AdvancementType.DOUBLE_FORFEIT:
            out.update(_players(m))
    for m in unsettled_matches(bracket):
        for pid in _players(m):
            out.discard(pid)  # beaten in the first grand final, and waiting to play the second
            stage = order[m.bracket_side] + m.round_number
            reached[pid] = max(stage, reached.get(pid, 0))
    seeds = {p.id: p.seed for p in bracket.participants if not p.withdrawn}
    alive = [pid for pid in reached if pid in seeds and pid not in out]
    return sorted(alive, key=lambda pid: (-reached[pid], seeds[pid]))


def get_placements(bracket: Bracket) -> list[Placement]:
    """Final placements computed from bracket structure (only meaningful once complete).

    In an elimination ended early, everyone still in shares the top ("Top 3"), listed in the order
    of how far they had got, below the winner if one was named.
    """
    if bracket.format in STANDINGS_FORMATS:
        return _standings_placements(bracket)
    if "ended" in bracket.config:
        return _elimination_placements(bracket)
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
        (_stage_value(m), m.loser_id, m.id)
        for m in bracket.matches
        if m.bracket_side is BracketSide.LOSERS
        and m.status is MatchStatus.COMPLETED
        and m.loser_id is not None
        and m.loser_id not in survivor_set
    ]
    losers += _both_out(bracket)
    _add_eliminated(placements, losers, len(survivors) + 1, seed_of, bracket)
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
    losers = [(_stage_value(m), m.loser_id, m.id) for m in played if m.loser_id is not None]
    losers += _both_out(bracket)
    _add_eliminated(placements, losers, len(survivors) + 1, seed_of, bracket)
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
    withdrawn = {p.id for p in bracket.participants if p.withdrawn}
    alive: list[Any] = []
    # The champion is first, decided yet or not. A final nobody turned up for leaves none.
    below = 1 if champion_id is None and is_complete(bracket) else 2
    if "ended" in bracket.config:
        # A withdrawn player left waiting in a match went out there.
        for m in unsettled_matches(bracket):
            last_match.update({pid: m for pid in _players(m) if pid in withdrawn})
        alive = [pid for pid in still_in(bracket) if pid != champion_id]
        first = len(placements) + 1
        label = ordinal(first) if len(alive) == 1 else f"Top {first + len(alive) - 1}"
        placements += [Placement(pid, i, label, "") for i, pid in enumerate(alive, start=first)]
        below = len(placements) + 1
    together = {pid: stage for stage, pid, _ in _both_out(bracket)}
    eliminated = [
        (together.get(pid, _stage_value(m)), pid, m.id)
        for pid, m in last_match.items()
        if pid != champion_id and pid not in alive
    ]
    _add_eliminated(placements, eliminated, below, seed_of, bracket)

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
