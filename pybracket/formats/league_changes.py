"""Changing a league season that is under way.

Results always stay, and so does every match before the round you name. ``postpone`` moves one match,
``reschedule`` gives the matches still to play new rounds, and ``split_league`` ends the season with
the top and bottom of the table playing among themselves. ``with_fixtures`` takes a rest of the
season you worked out yourself, and ``next_season`` carries the final table into a new one.
"""

from __future__ import annotations

import copy
from collections import Counter
from dataclasses import replace
from typing import Any

from ..advancement.engine import guard_ended, settle_initial
from ..errors import BracketStateError, ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.enums import MatchStatus
from ..models.match import Match
from ..models.participant import Participant
from ..models.season import Calendar, Matchups
from ..scheduling.rounds import Placed, schedule_rounds
from ..scheduling.venues import choose_hosts
from ..series import play_as_set
from ..tiebreakers.standings import get_standings
from .base import IdGen
from .league import (
    _build_round_matches,
    division_levels,
    label_divisions,
    league_conferences,
    league_divisions,
    round_label,
    round_limit,
    rounds_for,
)

__all__ = ["postpone", "reschedule", "split_league", "next_season"]

Meeting = tuple[Any, Any]


def postpone(
    league: Bracket, match_id: int, to_round: int | None = None, *, audit: Audit | None = None
) -> Bracket:
    """Move one unplayed match to another round. Its id and host stay the same.

    Left to itself it goes to the next round both teams are free in, or to a new one at the end of
    the season. ``to_round`` picks the round, earlier or later, and is refused if a team is busy.
    """
    b = _under_way(league, "postpone")
    match = next((m for m in b.matches if m.id == match_id), None)
    if match is None:
        raise ValidationError(f"No match {match_id} in this league.")
    if not _to_play(match):
        raise BracketStateError(f"Match {match_id} is already decided or under way, so it can't move.")
    limit = round_limit(b)
    if limit is None:
        raise ValidationError("An open season has no rounds to move a match between.")
    calendar: Calendar = b.config.get("calendar") or Calendar()
    teams = (match.participant1_id, match.participant2_id)
    load = Counter(
        (m.round_number, team)
        for m in b.matches
        if m is not match and m.status is not MatchStatus.NOT_NEEDED
        for team in (m.participant1_id, m.participant2_id)
    )
    shut = {(number, team) for team, away in calendar.unavailable for number in away}

    def busy(number: int) -> list[Any]:
        return [t for t in teams if load[number, t] >= limit or (number, t) in shut]

    if to_round is None:
        to_round = match.round_number + 1
        while busy(to_round) or to_round in calendar.off_rounds:
            to_round += 1
    elif to_round < 1:
        raise ValidationError("Rounds are numbered from 1.")
    elif taken := busy(to_round):
        names = " and ".join(p.name for p in b.participants if p.id in taken)
        raise ValidationError(f"{names} can't play in {round_label(b.config).lower()} {to_round}.")
    was, match.round_number = match.round_number, to_round
    _rearranged(b)
    data = {"match_id": match_id, "from_round": was, "to_round": to_round}
    record(b, "postpone", data=data, audit=audit)
    return b


def reschedule(
    league: Bracket,
    *,
    from_round: int,
    calendar: Calendar | dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Give the matches still to play from ``from_round`` on new rounds. Who plays whom is unchanged.

    ``calendar`` is the new plan, with rounds numbered as before: more rounds or fewer, a break, more
    matches a round, rounds a team can't make. Left out, the league's own calendar is used again,
    which closes the gaps a withdrawal leaves. Matches keep their ids. Matches already played ahead
    of time stay where they are, and home and away is evened out over the whole season.
    """
    b = _under_way(league, "reschedule")
    plan = _calendar(b, calendar)
    moving = _moving(b, from_round)
    if not moving:
        raise ValidationError(f"Nothing is left to play from round {from_round} on.")
    order = {p.id: i for i, p in enumerate(b.participants)}
    waiting: dict[Meeting, list[Match]] = {}
    for m in sorted(moving, key=lambda m: (m.round_number, m.id)):
        waiting.setdefault(_ordered(m.participant1_id, m.participant2_id, order), []).append(m)
    meetings = Counter({pair: len(ms) for pair, ms in waiting.items()})
    placed = _plan(b, league_divisions(b), meetings, plan, from_round, moving)
    for new, host in _hosted(b, moving, placed):
        m = waiting[_ordered(new.first, new.second, order)].pop(0)
        away = new.second if host == new.first else new.first
        m.round_number = new.round
        m.participant1_id, m.participant2_id = host, away
        m.metadata.update(home_id=host, away_id=away)
    _rearranged(b, plan)
    record(b, "reschedule", data={"from_round": from_round}, audit=audit)
    return b


def split_league(
    league: Bracket,
    groups: int | list[int] = 2,
    *,
    from_round: int,
    times: int = 1,
    calendar: Calendar | dict[str, Any] | None = None,
    audit: Audit | None = None,
) -> Bracket:
    """Split the table as it stands, and finish the season with each group playing among itself.

    ``groups`` is how many (as equal as possible, larger ones first) or their sizes from the top.
    Everyone in a group plays the others ``times`` more, from ``from_round`` on, in place of whatever
    was still to play then. Results so far keep counting. The groups become the league's divisions,
    so ``division_standings(league, 0)`` is the top group's table, and nobody can finish outside
    their group.
    """
    b = _under_way(league, "split_league")
    if times < 1:
        raise ValidationError("times must be at least 1.")
    plan = _calendar(b, calendar)
    dropped = {m.id for m in _moving(b, from_round)}
    early = [m.id for m in b.matches if _to_play(m) and m.id not in dropped]
    if early:
        raise BracketStateError(
            f"Matches {early} before round {from_round} haven't been played, so the table isn't "
            "settled. Report or postpone them first."
        )
    gone = {p.id for p in b.participants if p.withdrawn}
    table = [s.participant_id for s in get_standings(b) if s.participant_id not in gone]
    if isinstance(groups, int):
        if groups < 1:
            raise ValidationError("groups must be at least 1.")
        each, extra = divmod(len(table), groups)
        sizes = [each + (i < extra) for i in range(groups)]
    else:
        sizes = list(groups)
    if sum(sizes) != len(table) or min(sizes, default=0) < 2:
        raise ValidationError(
            f"{len(table)} teams can't be split into groups of {', '.join(map(str, sizes))}: the "
            "groups must take in everyone, with at least 2 in each."
        )
    rosters, at = [], 0
    for size in sizes:
        rosters.append(table[at : at + size])
        at += size
    order = {pid: i for i, pid in enumerate(table)}
    meetings = Counter(
        {
            _ordered(x, y, order): times
            for roster in rosters
            for i, x in enumerate(roster)
            for y in roster[i + 1 :]
        }
    )
    moving = [m for m in b.matches if m.id in dropped]
    placed = _plan(b, rosters, meetings, plan, from_round, moving)
    fixtures: list[list[Meeting]] = [[] for _ in range(max(m.round for m in placed) - from_round + 1)]
    for new, host in _hosted(b, moving, placed):
        away = new.second if host == new.first else new.first
        fixtures[new.round - from_round].append((host, away))
    division_of = {pid: d for d, roster in enumerate(rosters) for pid in roster}
    ids = IdGen(start=max((m.id for m in b.matches), default=0) + 1)
    new_matches = _build_round_matches(
        label_divisions(fixtures, division_of), int(b.config.get("best_of", 1)), ids, from_round
    )
    b.matches = [m for m in b.matches if m.id not in dropped] + new_matches
    # Anyone who withdrew keeps their place at the foot of the last group.
    rosters[-1] += [p.id for p in b.participants if p.id in gone]
    b.config["divisions"] = rosters
    b.config["explicit_divisions"] = True
    if len(rosters) > 1:
        b.config["tiered"] = True
    else:
        b.config.pop("tiered", None)
    for name in ("conferences", "cross_division", "intra_division"):
        b.config.pop(name, None)
    b.config["double"] = False
    b.config["matchups"] = Matchups(division=times)
    if "series" in b.config:  # these are new divisions, so what was set for the old ones is over
        kept = [row for row in b.config["series"].pop("matchups", ()) if isinstance(row[0], str)]
        if kept:
            b.config["series"]["matchups"] = kept
    _rearranged(b, plan)
    play_as_set(b, new_matches)
    settle_initial(b)
    record(b, "split_league", data={"from_round": from_round, "sizes": sizes}, audit=audit)
    return b


def next_season(league: Bracket, move: int = 0) -> tuple[list[Participant], list[list[Any]]]:
    """The teams seeded by this season's table, and their divisions, ready for ``generate_league``.

    ``move`` is how many teams go up and down between each division and the next, the first being
    the highest. With conferences, teams move within their own. With none moving, seeds follow the
    overall table, so ``divisions=2`` deals new divisions from it, while passing the divisions
    returned keeps them as they were. In a tiered league, a higher tier's teams always come first.
    Anyone who withdrew is left out.

    ```
    teams, divisions = next_season(league, move=2)
    generate_league(teams, divisions=divisions, tiered=True)
    ```
    """
    if league.format != "league":
        raise ValidationError(f"next_season is for a league, not a {league.format} bracket.")
    playing = {p.id: p for p in league.participants if not p.withdrawn}
    tables = [
        [s.participant_id for s in get_standings(league, roster) if s.participant_id in playing]
        for roster in league_divisions(league)
    ]
    if move < 0:
        raise ValidationError("move can't be negative.")
    order = [s.participant_id for s in get_standings(league) if s.participant_id in playing]
    if move:
        ladders = league_conferences(league) or [list(range(len(tables)))]
        if all(len(ladder) < 2 for ladder in ladders):
            raise ValidationError(
                "Promotion and relegation need at least 2 divisions"
                f"{' in a conference' if len(ladders) > 1 else ''}."
            )
        moved = list(tables)
        for ladder in ladders:
            for i, d in enumerate(ladder):
                above, below = ladder[max(0, i - 1) : i], ladder[i + 1 : i + 2]
                table = tables[d]
                if len(table) < move * (len(above) + len(below)):
                    raise ValidationError(
                        f"Division {d} has {len(table)} teams, too few to move {move} each way."
                    )
                down = [pid for a in above for pid in tables[a][-move:]]
                up = [pid for c in below for pid in tables[c][:move]]
                stay = table[move * len(above) : len(table) - move * len(below)]
                moved[d] = [*down, *stay, *up]
        tables = moved
    if move or league.config.get("tiered"):
        # Tier by tier. Where conferences have a division each on a tier, place by place.
        levels = division_levels(True, league.config.get("conferences"), len(tables))
        at = {pid: (levels[d], i) for d, table in enumerate(tables) for i, pid in enumerate(table)}
        order.sort(key=lambda pid: at[pid])
    teams = [replace(copy.deepcopy(playing[pid]), seed=i) for i, pid in enumerate(order, 1)]
    return teams, tables


# --------------------------------------------------------------------------------------
# Shared by the changes to a season under way
# --------------------------------------------------------------------------------------


def _under_way(league: Bracket, what: str) -> Bracket:
    if league.format != "league":
        raise ValidationError(f"{what} is for a league, not a {league.format} bracket.")
    guard_ended(league)
    if any(m.tiebreak_set for m in league.matches):
        raise BracketStateError("This league has tiebreak matches. cancel_tiebreak() first.")
    return copy.deepcopy(league)


def _to_play(m: Match) -> bool:
    return m.status is MatchStatus.READY and not m.games


def _moving(b: Bracket, from_round: int) -> list[Match]:
    if from_round < 1:
        raise ValidationError("Rounds are numbered from 1.")
    return [m for m in b.matches if m.round_number >= from_round and _to_play(m)]


def _calendar(b: Bracket, given: Calendar | dict[str, Any] | None) -> Calendar:
    if isinstance(given, dict):
        given = Calendar.from_spec(given)
    if given is not None:
        if given.open:
            raise ValidationError("A season with rounds can't become an open one part way through.")
        return given
    own: Calendar = b.config.get("calendar") or Calendar()
    if own.open:
        raise ValidationError("An open season has no rounds to change.")
    return own


def _ordered(x: Any, y: Any, order: dict[Any, int]) -> Meeting:
    return (x, y) if order[x] < order[y] else (y, x)


def _plan(
    b: Bracket,
    rosters: list[list[Any]],
    meetings: Counter[Meeting],
    calendar: Calendar,
    from_round: int,
    moving: list[Match],
) -> list[Placed]:
    """New rounds for ``meetings``, around whatever is staying put."""
    teams = {t for roster in rosters for t in roster}
    ids = {m.id for m in moving}
    taken = {
        (team, m.round_number)
        for m in b.matches
        if m.id not in ids and m.round_number >= from_round and m.status is not MatchStatus.NOT_NEEDED
        for team in (m.participant1_id, m.participant2_id)
        if team in teams
    }
    away = [(t, rounds) for t, rounds in calendar.unavailable if t in teams]
    pairs = {frozenset(pair) for pair in meetings}
    around = replace(
        calendar,
        unavailable=(*away, *((team, (number,)) for team, number in sorted(taken, key=repr))),
        fixed=tuple(
            f for f in calendar.fixed if f[0] >= from_round and frozenset(f[1:]) in pairs
        ),
    )
    return schedule_rounds(rosters, meetings, around, start=from_round)


def _hosted(b: Bracket, moving: list[Match], placed: list[Placed]) -> list[tuple[Placed, Any]]:
    """A host for each new match, evening out the home and away matches of the whole season."""
    ids = {m.id for m in moving}
    row: list[tuple[int, Any, Any, Any, Placed | None]] = [
        (
            m.round_number,
            m.participant1_id,
            m.participant2_id,
            m.metadata.get("home_id", m.participant1_id),
            None,
        )
        for m in b.matches
        if m.id not in ids and m.status is not MatchStatus.NOT_NEEDED
    ]
    row += [(p.round, p.first, p.second, p.first if p.pinned else None, p) for p in placed]
    row.sort(key=lambda r: r[0])
    hosts = choose_hosts(
        [(x, y, r) for r, x, y, _, _ in row],
        {i: host for i, (_, _, _, host, _) in enumerate(row) if host is not None},
        seed=0,
    )
    return [(p, host) for (*_, p), host in zip(row, hosts, strict=True) if p is not None]


def _rearranged(b: Bracket, calendar: Calendar | None = None) -> None:
    """Record that matches have moved since the options were applied.

    The options stay, since a late entrant still needs to know who to play and when. But the season
    can't be made again from them, so a rebuild reads the schedule off the board.
    """
    if not b.config.get("manual_schedule"):
        b.config["rearranged"] = True
    if calendar is not None and calendar != Calendar():
        b.config["calendar"] = calendar
    b.rounds = rounds_for(b.matches, b.config)
    play_as_set(b, ())
