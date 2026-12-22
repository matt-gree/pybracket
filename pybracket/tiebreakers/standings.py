from __future__ import annotations

from typing import Any

from ..errors import ParticipantNotFoundError
from ..models.bracket import Bracket
from ..models.enums import SettlePolicy
from ..models.match import Match
from ..models.points import PointsSystem
from ..models.standing import Standing
from .accumulated import AccumulatedTiebreaker
from .base import RelationalTiebreaker, StandingsContext, Tiebreaker
from .buchholz import BuchholzTiebreaker
from .head_to_head import HeadToHeadTiebreaker
from .mini_league import MiniLeagueTiebreaker
from .mtg import (
    MTR_FLOOR,
    GameWinPercentage,
    OpponentGameWinPercentage,
    OpponentMatchWinPercentage,
)
from .stat_tiebreaker import StatTiebreaker
from .win_count import WinCountTiebreaker

__all__ = [
    "average_scores",
    "get_standings",
    "default_tiebreakers",
    "serialize_tiebreakers",
    "deserialize_tiebreakers",
]


def default_tiebreakers() -> list[Tiebreaker]:
    return [WinCountTiebreaker(), HeadToHeadTiebreaker()]


def serialize_tiebreakers(tiebreakers: list[Tiebreaker]) -> list[dict[str, Any]]:
    return [tb.to_spec() for tb in tiebreakers]


def deserialize_tiebreakers(
    specs: list[dict[str, Any]] | None,
    participants: list[Any] | None = None,
) -> list[Tiebreaker]:
    if not specs:
        return default_tiebreakers()
    chain: list[Tiebreaker] = []
    for spec in specs:
        kind = spec.get("type")
        if kind == "win_count":
            chain.append(WinCountTiebreaker())
        elif kind == "head_to_head":
            chain.append(HeadToHeadTiebreaker())
        elif kind == "buchholz":
            chain.append(BuchholzTiebreaker(truncated=bool(spec.get("truncated", False))))
        elif kind == "accumulated":
            chain.append(
                AccumulatedTiebreaker(
                    input=spec["input"],
                    agg=spec.get("agg", "diff"),
                    higher_is_better=bool(spec.get("higher_is_better", True)),
                )
            )
        elif kind == "mini_league":
            chain.append(MiniLeagueTiebreaker())
        elif kind == "opp_match_win_pct":
            chain.append(OpponentMatchWinPercentage(floor=float(spec.get("floor", MTR_FLOOR))))
        elif kind == "game_win_pct":
            chain.append(GameWinPercentage(floor=float(spec.get("floor", MTR_FLOOR))))
        elif kind == "opp_game_win_pct":
            chain.append(OpponentGameWinPercentage(floor=float(spec.get("floor", MTR_FLOOR))))
        elif kind == "stat":
            tb = StatTiebreaker(
                stat_key=spec["stat_key"],
                higher_is_better=bool(spec.get("higher_is_better", True)),
                default=float(spec.get("default", 0.0)),
            )
            if participants is not None:
                tb.bind(participants)
            chain.append(tb)
    return chain or default_tiebreakers()


def _points_system(bracket: Bracket) -> PointsSystem | None:
    return PointsSystem.coerce(bracket.config.get("points_system"))


def _build_chain(bracket: Bracket) -> list[Tiebreaker]:
    specs = bracket.config.get("tiebreakers")
    chain = deserialize_tiebreakers(specs, bracket.participants)
    # Primary sort: points when a PointsSystem is configured, else match wins (today's behaviour).
    primary: Tiebreaker = (
        AccumulatedTiebreaker("points", "for")
        if _points_system(bracket) is not None
        else WinCountTiebreaker()
    )
    if not any(tb.name == primary.name for tb in chain):
        chain = [primary, *chain]
    return chain


def get_standings(
    bracket: Bracket, participant_ids: list[Any] | None = None
) -> list[Standing]:
    """Rank participants by the scalar tiebreaker chain, then relational cohort reorders.

    Scalar tiebreakers (win count, accumulated stats, …) build a sort key and rank the whole
    field. Relational tiebreakers (head-to-head, mini-league) then reorder, in chain order, only
    the cohorts the scalars left tied — their answer depends on which participants are tied, so
    they cannot be a global score. A cohort no tiebreaker can separate shares a rank.

    ``participant_ids`` restricts ranking to a subset (e.g. one league division's teams), ranked
    by their full record against everyone they played; the rest of the field is ignored.

    A bracket ended early is ranked by the :class:`~pybracket.SettlePolicy` it was ended with, and
    its no-shows come last. Where that ranks by average, ``tiebreaker_scores`` holds averages, and
    players level on the first of them are separated by who played more matches.
    """
    pids = (
        list(participant_ids)
        if participant_ids is not None
        else [p.id for p in bracket.participants]
    )
    known = {p.id for p in bracket.participants}
    missing = [pid for pid in pids if pid not in known]
    if missing:
        raise ParticipantNotFoundError(
            f"participant_ids {missing!r} are not in this bracket.", participant_ids=missing
        )
    return _table(bracket, pids)


def average_scores(bracket: Bracket) -> dict[Any, tuple[float, ...]]:
    """Each player's tiebreaker scores per match, to compare finishers of different pools."""
    rows = _table(bracket, [p.id for p in bracket.participants], average=True)
    return {
        s.participant_id: tuple(
            score for name, score in s.tiebreaker_scores.items() if name != "matches_played"
        )
        for s in rows
    }


def _table(bracket: Bracket, pids: list[Any], average: bool = False) -> list[Standing]:
    ended = bracket.config.get("ended") or {}
    settle = SettlePolicy(ended.get("settle", SettlePolicy.TOTAL))
    no_shows = set(ended.get("no_shows", ()))
    average = average or settle is not SettlePolicy.TOTAL
    counted = [m for m in bracket.matches if m.tiebreak_set is None]
    if not no_shows:
        return _rank(bracket, pids, counted, average)
    if settle is SettlePolicy.DROP_NO_SHOWS:
        counted = [m for m in counted if not no_shows & {m.participant1_id, m.participant2_id}]
    table = _rank(bracket, [pid for pid in pids if pid not in no_shows], counted, average)
    # The no-shows keep the record they really had, below everyone else.
    everything = [m for m in bracket.matches if m.tiebreak_set is None]
    last = _rank(bracket, [pid for pid in pids if pid in no_shows], everything, average)
    for s in last:
        s.rank += len(table)
        s.no_show = True
    return table + last


def _rank(
    bracket: Bracket, pids: list[Any], matches: list[Match], average: bool
) -> list[Standing]:
    """The table of ``pids`` over ``matches``, on totals or on averages."""
    ctx = StandingsContext(
        matches,
        pids,
        points_system=_points_system(bracket),
        bye_scores_win=bracket.format == "swiss",
    )
    chain = _build_chain(bracket)
    scalars = [tb for tb in chain if not isinstance(tb, RelationalTiebreaker)]
    relationals = [tb for tb in chain if isinstance(tb, RelationalTiebreaker)]

    score_map: dict[Any, dict[str, float]] = {
        pid: {tb.name: tb.score(pid, ctx) for tb in scalars} for pid in pids
    }
    keys = [tb.name for tb in scalars]
    if average:
        for pid in pids:
            for tb in scalars:
                score_map[pid][tb.name] /= _sample(tb, pid, ctx)
            score_map[pid]["matches_played"] = float(ctx.matches_played(pid))
        keys.insert(1, "matches_played")
    score_key: dict[Any, tuple[float, ...]] = {
        pid: tuple(score_map[pid][key] for key in keys) for pid in pids
    }
    seed_of = {p.id: p.seed for p in bracket.participants}
    withdrawn_ids = {p.id for p in bracket.participants if p.withdrawn}

    order = sorted(pids, key=lambda pid: (tuple(-s for s in score_key[pid]), seed_of[pid]))
    groups = _scalar_groups(order, score_key)
    for tb in relationals:
        groups = _refine_cohorts(groups, tb, ctx, seed_of)
    played_off = [m for m in bracket.matches if m.tiebreak_set is not None]
    for number in sorted({m.tiebreak_set or 0 for m in played_off}):
        decider = _TiebreakSet([m for m in played_off if m.tiebreak_set == number])
        groups = _refine_cohorts(groups, decider, ctx, seed_of)

    standings: list[Standing] = []
    rank = 1
    for group in groups:
        for pid in group:
            standings.append(
                Standing(
                    participant_id=pid,
                    rank=rank,
                    wins=ctx.wins[pid],
                    losses=ctx.losses[pid],
                    draws=ctx.draws[pid],
                    points=ctx.points[pid],
                    advancement_type_counts=dict(ctx.adv_counts[pid]),
                    tiebreaker_scores=dict(score_map[pid]),
                    stat_totals={
                        name: {
                            "for": ctx.stat_for[pid].get(name, 0.0),
                            "against": ctx.stat_against[pid].get(name, 0.0),
                        }
                        for name in sorted(
                            set(ctx.stat_for[pid]) | set(ctx.stat_against[pid])
                        )
                    },
                    withdrawn=pid in withdrawn_ids,
                )
            )
        rank += len(group)
    return standings


class _TiebreakSet:
    """Wins in one set of tiebreak matches, for the players still level when it was played."""

    name = "tiebreak"

    def __init__(self, matches: list[Match]) -> None:
        self.matches = matches

    def cohort_value(self, participant_id: Any, cohort: set[Any], ctx: StandingsContext) -> float:
        won = [m for m in self.matches if m.winner_id == participant_id and m.loser_id in cohort]
        return float(len(won))


def _sample(tb: Tiebreaker, pid: Any, ctx: StandingsContext) -> int:
    """How many matches, games or opponents a tiebreaker's score adds up over, at least 1.

    A score that isn't a sum (a percentage, a rating the caller supplied) is left alone.
    """
    n = 1
    if isinstance(tb, WinCountTiebreaker):
        n = ctx.matches_played(pid)
    elif isinstance(tb, AccumulatedTiebreaker) and tb.agg in ("for", "against", "diff"):
        per_match = tb.input in ("wins", "draws", "points")
        n = ctx.matches_played(pid) if per_match else ctx.count[pid]
    elif isinstance(tb, BuchholzTiebreaker):
        n = len(ctx.opponents[pid]) - tb.truncated
    return max(n, 1)


def _scalar_groups(
    order: list[Any], score_key: dict[Any, tuple[float, ...]]
) -> list[list[Any]]:
    """Partition the scalar-sorted order into cohorts sharing an identical score key."""
    groups: list[list[Any]] = []
    i, n = 0, len(order)
    while i < n:
        j = i + 1
        while j < n and score_key[order[j]] == score_key[order[i]]:
            j += 1
        groups.append(order[i:j])
        i = j
    return groups


def _refine_cohorts(
    groups: list[list[Any]],
    tb: RelationalTiebreaker | _TiebreakSet,
    ctx: StandingsContext,
    seed_of: dict[Any, int],
) -> list[list[Any]]:
    """Reorder each still-tied cohort by a relational tiebreaker, splitting where it separates."""
    refined: list[list[Any]] = []
    for group in groups:
        if len(group) == 1:
            refined.append(group)
            continue
        cohort = set(group)
        value = {pid: tb.cohort_value(pid, cohort, ctx) for pid in group}
        ordered = sorted(group, key=lambda pid: (-value[pid], seed_of[pid]))
        i, n = 0, len(ordered)
        while i < n:
            j = i + 1
            while j < n and value[ordered[j]] == value[ordered[i]]:
                j += 1
            refined.append(ordered[i:j])
            i = j
    return refined
