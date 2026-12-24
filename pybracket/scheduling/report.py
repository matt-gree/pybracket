"""What a season gives each team, in a form an organizer can check before posting it."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..errors import ValidationError
from ..formats.league import (
    league_divisions,
    league_levels,
    league_places,
    league_schedule,
    round_label,
)
from ..models.bracket import Bracket
from ..models.enums import MatchStatus
from ..models.season import Calendar, Matchups

__all__ = ["schedule_report", "ScheduleReport", "TeamSchedule"]


@dataclass(frozen=True)
class TeamSchedule:
    """One team's season."""

    participant_id: Any
    name: str
    matches: int
    home: int
    away: int
    longest_run: int  # most matches in a row at home, or in a row away
    idle_rounds: tuple[int, ...]  # rounds others play and this team doesn't
    opponents: tuple[Any, ...]  # in the order they are played
    opponent_strength: float  # average place of the teams faced (see ``league_places``)


@dataclass(frozen=True)
class ScheduleReport:
    """Every team's season, and ``notes`` on anything uneven or asked for that couldn't be done."""

    rounds: int
    matches: int
    teams: tuple[TeamSchedule, ...]
    notes: tuple[str, ...]
    tracks_homes: bool = True

    def __str__(self) -> str:
        head = ["", "Matches", *(["Home", "Away"] if self.tracks_homes else []), "Off", "Opponents"]
        rows = [head]
        for t in self.teams:
            homes = [str(t.home), str(t.away)] if self.tracks_homes else []
            off = ", ".join(map(str, t.idle_rounds)) or "-"
            rows.append([t.name, str(t.matches), *homes, off, f"{t.opponent_strength:.1f}"])
        width = [max(len(r[i]) for r in rows) for i in range(len(head))]
        lines = [
            "  ".join(c.ljust(w) if i == 0 else c.rjust(w)
                      for i, (c, w) in enumerate(zip(row, width, strict=True))).rstrip()
            for row in rows
        ]
        title = f"{self.matches} matches over {self.rounds} rounds"
        return "\n".join([title, "", *lines, *(["", *self.notes] if self.notes else [])])


def schedule_report(league: Bracket) -> ScheduleReport:
    """Check a league's schedule: matches, home and away, rounds off and opposition per team.

    Read from the board as it stands, so it is as true of a schedule supplied or changed by hand as
    of a generated one. ``print(schedule_report(league))`` lays it out as a table.
    """
    if league.format != "league":
        raise ValidationError(f"schedule_report is for a league, not a {league.format} bracket.")
    dropped = {
        m.id for m in league.matches if m.status is MatchStatus.NOT_NEEDED or m.tiebreak_set
    }
    calendar: Calendar = league.config.get("calendar") or Calendar()
    rounds = [
        (r.number, [f for f in r.fixtures if f.match_id not in dropped])
        for r in league_schedule(league)
    ]
    rounds = [(n, fixtures) for n, fixtures in rounds if fixtures]
    place = league_places(league)
    shut = {(t, n) for t, away in calendar.unavailable for n in away}
    tracks = league.config.get("homes", "balanced") == "balanced"

    teams = []
    for p in league.participants:
        faced: list[Any] = []
        hosted: list[bool] = []
        idle: list[int] = []
        for number, fixtures in rounds:
            mine = [f for f in fixtures if p.id in (f.home_id, f.away_id)]
            if not mine and (p.id, number) not in shut:
                idle.append(number)
            for f in mine:
                hosted.append(f.home_id == p.id)
                faced.append(f.away_id if f.home_id == p.id else f.home_id)
        teams.append(
            TeamSchedule(
                participant_id=p.id,
                name=p.name,
                matches=len(faced),
                home=sum(hosted),
                away=len(hosted) - sum(hosted),
                longest_run=_longest_run(hosted),
                idle_rounds=() if calendar.open else tuple(idle),
                opponents=tuple(faced),
                opponent_strength=sum(place[o] for o in faced) / len(faced) if faced else 0.0,
            )
        )
    names = {p.id: p.name for p in league.participants}
    notes = _notes(league, teams, rounds, names, tracks, calendar)
    return ScheduleReport(
        rounds=len(rounds),
        matches=sum(len(f) for _, f in rounds),
        teams=tuple(teams),
        notes=tuple(notes),
        tracks_homes=tracks,
    )


def _longest_run(row: list[bool]) -> int:
    best = run = 0
    for i, value in enumerate(row):
        run = run + 1 if i and value == row[i - 1] else 1
        best = max(best, run)
    return best


def _notes(
    league: Bracket,
    teams: list[TeamSchedule],
    rounds: list[tuple[int, list[Any]]],
    names: dict[Any, str],
    tracks: bool,
    calendar: Calendar,
) -> list[str]:
    out: list[str] = []
    word = round_label(league.config).lower()

    # Tiers have a table each, so only teams on the same one need the same number of matches.
    levels, rosters = league_levels(league), league_divisions(league)
    level_of = {pid: at for at, r in zip(levels, rosters, strict=True) for pid in r}
    matchups: Matchups | None = league.config.get("matchups")
    unequal = False
    for level in sorted(set(levels)):
        peers = [t for t in teams if level_of[t.participant_id] == level]
        counts = Counter(t.matches for t in peers)
        usual = matchups.matches if matchups and matchups.matches else counts.most_common(1)[0][0]
        unequal = unequal or max(counts) - min(counts) > 1
        for extra, what in ((-1, "fewer"), (1, "more")):
            odd = [t for t in peers if (t.matches - usual) * extra > 0]
            if odd:
                by = sorted({abs(t.matches - usual) for t in odd})
                much = str(by[0]) if len(by) == 1 else f"{by[0]} to {by[-1]}"
                out.append(f"{_list(odd)} {_play(odd)} {much} {what} than {usual} matches.")
    if unequal and league.config.get("rank_by", "total") == "total":
        out.append(
            "The table ranks on totals, which favours whoever plays more. "
            "rank_by='average' ranks on each match played."
        )
    if tracks:
        uneven = [t for t in teams if abs(t.home - t.away) > 1]
        if uneven:
            out.append(f"Home and away differ by more than one for {_list(uneven)}.")
        streaks = [t for t in teams if t.longest_run > 2]
        if streaks:
            out.append(f"Three or more in a row at home or away for {_list(streaks)}.")
    gaps = {
        t.participant_id: next((a for a, b in zip(t.idle_rounds, t.idle_rounds[1:], strict=False)
                      if b == a + 1), None)
        for t in teams
    }
    resting = [t for t in teams if gaps[t.participant_id]]
    if len(resting) > 2:
        out.append(f"{_list(resting)} are off two {word}s running at some point.")
    else:
        out += [
            f"{t.name} is off two {word}s running, from {word} {gaps[t.participant_id]}."
            for t in resting
        ]

    if calendar.rematch_gap:
        last: dict[frozenset[Any], int] = {}
        for number, fixtures in rounds:
            for f in fixtures:
                pair = frozenset((f.home_id, f.away_id))
                if pair in last and number - last[pair] < calendar.rematch_gap:
                    a, b = names[f.home_id], names[f.away_id]
                    out.append(f"{a} and {b} meet again after {number - last[pair]} {word}s, "
                               f"in {word} {number}. You asked for {calendar.rematch_gap}.")
                last[pair] = number
    if not isinstance(calendar.interleague, str):
        for number, fixtures in rounds:
            inside = sum(f.division is not None for f in fixtures)
            if number in calendar.interleague and inside:
                out.append(f"{word.capitalize()} {number} has {inside} matches within divisions, "
                           "though you kept it for matches between them.")
    return out


def _list(teams: list[TeamSchedule]) -> str:
    names = [t.name for t in teams]
    if len(names) > 4:
        return f"{len(names)} teams"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _play(teams: list[TeamSchedule]) -> str:
    return "plays" if len(teams) == 1 else "play"
