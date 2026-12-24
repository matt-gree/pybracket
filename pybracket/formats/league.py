from __future__ import annotations

import copy
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..advancement.engine import settle_initial
from ..errors import ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.cross_division import PAIRINGS, CrossDivision
from ..models.enums import BracketSide, BracketState
from ..models.match import Match
from ..models.participant import Participant
from ..models.points import PointsSystem
from ..models.round import Round
from ..models.season import Calendar, Matchups, Pick
from ..models.standing import Standing
from ..scheduling.matchups import season_matchups, strength_places
from ..scheduling.rounds import SPARE_ROUNDS, Placed, schedule_rounds
from ..scheduling.runs import trade_rounds
from ..scheduling.venues import choose_hosts
from ..seeding.pool_seeding import pool_sizes, snake_pool_assignment
from ..tiebreakers.base import Tiebreaker
from ..tiebreakers.standings import get_standings, serialize_tiebreakers
from ..utils.validation import validate_participants
from .base import IdGen, make_match

__all__ = [
    "generate_league",
    "league_divisions",
    "division_standings",
    "league_conferences",
    "conference_standings",
    "league_places",
    "league_schedule",
    "ScheduledRound",
    "Fixture",
]


@dataclass(frozen=True)
class Fixture:
    """One scheduled game in a league read-model: who hosts whom, in which division."""

    match_id: int
    home_id: Any
    away_id: Any
    division: int | None  # None for a cross-division game


@dataclass(frozen=True)
class ScheduledRound:
    number: int
    fixtures: list[Fixture]
    name: str = ""


def _explicit_rosters(
    groups: list[list[Any]], participants: list[Participant], intra: bool
) -> list[list[Any]]:
    """Check TO-chosen divisions name every participant exactly once; seed-order each roster."""
    if not groups:
        raise ValidationError("divisions must name at least one division.")
    listed = [pid for group in groups for pid in group]
    known = {p.id for p in participants}
    unknown = [pid for pid in listed if pid not in known]
    if unknown:
        raise ValidationError(f"divisions name unknown participants {unknown!r}.")
    twice = sorted({pid for pid in listed if listed.count(pid) > 1}, key=repr)
    if twice:
        raise ValidationError(f"divisions list {twice!r} more than once.")
    missing = [p.id for p in participants if p.id not in set(listed)]
    if missing:
        raise ValidationError(f"divisions leave out {missing!r}; every participant needs one.")
    smallest = 2 if intra else 1
    if any(len(group) < smallest for group in groups):
        raise ValidationError(
            "Each division needs at least two teams to play a round-robin within it."
            if intra
            else "Each division needs at least one team."
        )
    seed_of = {p.id: p.seed for p in participants}
    return [sorted(group, key=lambda pid: seed_of[pid]) for group in groups]


def _validate_fixtures(
    fixtures: list[list[tuple[Any, Any]]],
    participants: list[Participant],
    first_round: int = 1,
    per_round: int = 1,
) -> None:
    """Check a TO-supplied schedule is playable. Teams may meet more than once across rounds.

    ``first_round`` is where the first supplied round lands, so a tail rebuild
    (:func:`with_fixtures`) reports the round the TO actually typed rather than always ``1``.
    """
    known = {p.id for p in participants}
    if not any(fixtures):
        raise ValidationError("fixtures must contain at least one round of matches.")
    for number, supplied in enumerate(fixtures, first_round):
        played: Counter[Any] = Counter()
        for pair in supplied:
            if len(pair) != 2:
                raise ValidationError(
                    f"Round {number}: each fixture must be a (home_id, away_id) pair."
                )
            home, away = pair
            unknown = {home, away} - known
            if unknown:
                raise ValidationError(
                    f"Round {number}: no such participant "
                    f"{', '.join(repr(u) for u in sorted(unknown, key=repr))}."
                )
            if home == away:
                raise ValidationError(f"Round {number}: {home!r} cannot host itself.")
            played.update((home, away))
        over = sorted((t for t, n in played.items() if n > per_round), key=repr)
        if over:
            often = "twice" if per_round == 1 else f"more than {per_round} times"
            raise ValidationError(f"Round {number}: {', '.join(map(repr, over))} plays {often}.")


def _build_round_matches(
    round_fixtures: list[list[tuple[Any, Any, int | None]]],
    best_of: int,
    id_gen: IdGen,
    first_round: int = 1,
) -> list[Match]:
    """Build the matches for consecutive rounds starting at ``first_round``. An empty one is off."""
    matches: list[Match] = []
    for number, pairs in enumerate(round_fixtures, first_round):
        for home, away, division in pairs:
            m = make_match(
                id_gen(),
                number,
                BracketSide.WINNERS,
                participant1_id=home,
                participant2_id=away,
                metadata={
                    "home_id": home,
                    "away_id": away,
                    "division": division,
                },
            )
            m.best_of = best_of
            matches.append(m)
    return matches


def round_limit(bracket: Bracket) -> int | None:
    """The most matches one participant plays in a round, or None where there is no limit."""
    calendar = bracket.config.get("calendar") if bracket.format == "league" else None
    if calendar is None:
        return 1
    return None if calendar.open else int(calendar.per_round)


def round_label(config: dict[str, Any]) -> str:
    """What this league calls a round: "Round", or the organizer's own word, such as "Week"."""
    calendar = config.get("calendar")
    return calendar.label if calendar is not None else "Round"


def rounds_for(matches: list[Match], config: dict[str, Any]) -> list[Round]:
    """Derive the rounds from the matches, so the two cannot disagree about the season's shape."""
    best_of, label = int(config.get("best_of", 1)), round_label(config)
    by_round: dict[int, list[int]] = {}
    for m in matches:
        by_round.setdefault(m.round_number, []).append(m.id)
    return [
        Round(
            number=number,
            bracket_side=BracketSide.WINNERS,
            match_ids=by_round[number],
            name=f"{label} {number}",
            best_of=best_of if best_of > 1 else None,
        )
        for number in sorted(by_round)
    ]


def _as_matchups(
    double: bool, cross: CrossDivision | None, intra_division: bool, division_count: int
) -> Matchups:
    """The shorthand options, as the rules they stand for."""
    others: int | Pick = 0
    if cross is not None:
        if division_count < 2:
            raise ValidationError("cross_division needs at least two divisions.")
        if cross.pairing not in PAIRINGS:
            raise ValidationError(f"cross_division.pairing must be one of {sorted(PAIRINGS)}.")
        times = 2 if cross.repeat_home_away else 1
        if cross.pairing == "round_robin":
            others = times
        elif cross.games_per_team < 1:
            raise ValidationError("cross_division.games_per_team must be >= 1.")
        else:
            by = {"balanced": "closest", "top_seed_favored": "apart"}.get(cross.pairing, "random")
            others = Pick(cross.games_per_team, by=by, times=times)
    division = 0 if not intra_division else 2 if double else 1
    return Matchups(division=division, others=others, seed=cross.seed if cross else 0)


def league_rules(bracket: Bracket) -> Matchups:
    """Who plays whom in this league, whichever options it was made with."""
    config = bracket.config
    rules: Matchups | None = config.get("matchups")
    if rules is not None:
        return rules
    return _as_matchups(
        bool(config.get("double")),
        config.get("cross_division"),
        config.get("intra_division", True),
        len(config.get("divisions") or [[]]),
    )


def _conference_of(conferences: int | list[list[int]] | None, divisions: int) -> list[int]:
    """Each division's conference. Without conferences, every division is its own."""
    if conferences is None:
        return list(range(divisions))
    if isinstance(conferences, int):
        if conferences < 1 or divisions % conferences:
            raise ValidationError(
                f"{divisions} divisions can't be split evenly into {conferences} conferences. "
                "List the divisions of each instead."
            )
        size = divisions // conferences
        return [d // size for d in range(divisions)]
    listed = [d for group in conferences for d in group]
    if sorted(listed) != list(range(divisions)):
        raise ValidationError(
            f"conferences must list every division (0 to {divisions - 1}) exactly once."
        )
    return [next(c for c, group in enumerate(conferences) if d in group) for d in range(divisions)]


def division_levels(
    tiered: bool, conferences: int | list[list[int]] | None, divisions: int
) -> list[int]:
    """Each division's level, 0 being the top. All equals, unless the league is tiered.

    In a tiered league they are listed best first or, with conferences, best first in each one.
    """
    if not tiered:
        return [0] * divisions
    if conferences is None:
        return list(range(divisions))
    conference_of = _conference_of(conferences, divisions)
    if isinstance(conferences, int):
        return [conference_of[:d].count(conference_of[d]) for d in range(divisions)]
    return [conferences[conference_of[d]].index(d) for d in range(divisions)]


def _deal(participants: list[Participant], levels: list[int]) -> list[list[Participant]]:
    """Teams dealt into divisions by seed: the best to the top level, and evenly within a level."""
    ordered = sorted(participants, key=lambda p: p.seed)
    by_level = sorted(range(len(levels)), key=lambda d: (levels[d], d))
    size = dict(zip(by_level, pool_sizes(len(ordered), len(levels)), strict=True))
    out: list[list[Participant]] = [[] for _ in levels]
    at = 0
    for level in sorted(set(levels)):
        own = [d for d in by_level if levels[d] == level]
        count = sum(size[d] for d in own)
        for d, roster in zip(own, snake_pool_assignment(ordered[at : at + count], len(own)),
                             strict=True):
            out[d] = roster
        at += count
    return out


def _placed(
    rosters: list[list[Any]],
    conference_of: list[int],
    levels: list[int],
    matchups: Matchups,
    calendar: Calendar,
) -> list[Placed]:
    """Every match with its round. A draw that would need an extra round is made again first."""
    tries = [(False, SPARE_ROUNDS)]
    if matchups.draws:
        tries = [(False, 0), (True, 0), *(tries if calendar.rounds is None else [])]
    must_meet = [(a, b) for _, a, b in calendar.fixed]
    failed: ValidationError | None = None
    tried: list[Any] = []
    for by_round, spare in tries:
        meetings = season_matchups(
            rosters, conference_of, matchups, must_meet, levels=levels, by_round=by_round
        )
        if not meetings:
            raise ValidationError("These matchups leave nobody to play.")
        if (meetings, spare) in tried:
            continue
        tried.append((meetings, spare))
        try:
            return schedule_rounds(rosters, meetings, calendar, seed=matchups.seed, spare=spare)
        except ValidationError as error:
            failed = failed or error
    assert failed is not None
    raise failed


def _generated_fixtures(
    rosters: list[list[Any]],
    conference_of: list[int],
    levels: list[int],
    matchups: Matchups,
    calendar: Calendar,
    homes: bool,
) -> list[list[tuple[Any, Any]]]:
    """The season as rounds of ``(home, away)``: who plays whom, then when, then where."""
    placed = _placed(rosters, conference_of, levels, matchups, calendar)
    hosts = choose_hosts(
        [(m.first, m.second, m.round) for m in placed],
        {i: m.first for i, m in enumerate(placed) if m.pinned},
        seed=matchups.seed,
    )
    if homes:
        div = {pid: d for d, roster in enumerate(rosters) for pid in roster}
        across = [div[m.first] != div[m.second] for m in placed]
        placed, hosts = trade_rounds(placed, hosts, calendar, across, seed=matchups.seed)
    out: list[list[tuple[Any, Any]]] = [[] for _ in range(max(m.round for m in placed))]
    for m, host in zip(placed, hosts, strict=True):
        out[m.round - 1].append((host, m.second if host == m.first else m.first))
    return out


def generate_league(
    participants: list[Participant],
    *,
    divisions: int | list[list[Any]] = 1,
    conferences: int | list[list[int]] | None = None,
    tiered: bool = False,
    double: bool = False,
    best_of: int = 1,
    points: PointsSystem | None = None,
    cross_division: CrossDivision | None = None,
    matchups: Matchups | dict[str, Any] | None = None,
    calendar: Calendar | dict[str, Any] | None = None,
    homes: str = "balanced",
    rank_by: str = "total",
    tiebreakers: list[Tiebreaker] | None = None,
    fixtures: list[list[tuple[Any, Any]]] | None = None,
    state: BracketState | str = BracketState.PUBLISHED,
    audit: Audit | None = None,
    intra_division: bool = True,
) -> Bracket:
    """Generate a league season. With no options, everyone plays everyone once.

    The choices are separate, and any of them go together:

    - ``divisions``: how many (teams are snake-seeded into them), or the divisions themselves as
      lists of participant ids. ``conferences`` groups them: how many, or lists of division numbers.
    - ``tiered``: the divisions are levels, best first, instead of equals. The best seeds go in the
      top one, and its last team counts as stronger than the next one's first. With conferences,
      each has its own levels.
    - ``matchups``: who plays whom and how often (:class:`Matchups`).
    - ``calendar``: how long the season is, and what has to go where (:class:`Calendar`).
    - ``homes``: ``"balanced"`` shares home matches out evenly. ``"split"`` says every match has a
      game at each team's home, and ``"none"`` that homes don't matter; the home team is then only
      the one listed first.
    - ``rank_by``: ``"total"`` ranks tables on wins (or points), ``"average"`` on wins (or points)
      per match, for a league where some play more matches than others.

    Within a division, seed order is the order of strength, so seed a new season from the last
    one's table. That is what "your equal in the other division" means.

    ``schedule_report(league)`` shows what the season gives each team, and anything asked for that
    couldn't be done. What can't be broken (see :class:`Calendar`) raises instead, saying why.

    ``double``, ``cross_division`` and ``intra_division`` are shorthands for common matchups: a home
    and away league, some matches against other divisions, and none within your own.

    ``fixtures`` hands the schedule to the TO instead: a list of rounds, each a list of
    ``(home_id, away_id)``. It replaces ``matchups`` and the shorthands, and the calendar may then
    only set ``per_round`` and ``label``. ``divisions`` still applies, labelling each match by its
    teams' divisions (``None`` when they differ).

    Everything lives in **one** bracket. Per-division tables come from :func:`division_standings`,
    the overall table from ``get_standings``. Each match carries schedule metadata the engine never
    reads (``home_id``, ``away_id``, ``division``), which the TO may edit freely. An even
    ``best_of`` requires a draws-enabled points system.
    """
    validate_participants(participants)
    if isinstance(matchups, dict):
        matchups = Matchups.from_spec(matchups)
    if isinstance(calendar, dict):
        calendar = Calendar.from_spec(calendar)
    explicit = not isinstance(divisions, int)
    if isinstance(divisions, int):
        if divisions < 1:
            raise ValidationError("divisions must be a positive integer.")
        if divisions > len(participants) // 2:
            raise ValidationError("Each division needs at least two teams.")
    division_count = divisions if isinstance(divisions, int) else len(divisions)
    if homes not in ("balanced", "split", "none"):
        raise ValidationError("homes must be 'balanced', 'split' or 'none'.")
    if rank_by not in ("total", "average"):
        raise ValidationError("rank_by must be 'total' or 'average'.")
    if tiered and division_count < 2:
        raise ValidationError("A tiered league needs at least 2 divisions.")
    if best_of < 1:
        raise ValidationError("best_of must be a positive integer.")
    if best_of % 2 == 0 and (points is None or not points.draws_allowed):
        raise ValidationError(
            "An even best_of needs a PointsSystem(draws_allowed=True) (a level series draws)."
        )
    if not intra_division and cross_division is None and fixtures is None:
        raise ValidationError(
            "intra_division=False leaves only cross-division games, so it needs a "
            "cross_division (CrossDivision(pairing='round_robin') plays every other side)."
        )
    shorthand = [
        name
        for name, used in (
            ("double", double),
            ("cross_division", cross_division is not None),
            ("intra_division", not intra_division),
        )
        if used
    ]
    if matchups is not None and shorthand:
        raise ValidationError(f"matchups already say who plays whom; drop {shorthand[0]}.")
    # Each of these generates a schedule, which a supplied one replaces. Honouring one would mean
    # silently overriding the other, so refuse rather than pick.
    if fixtures is not None:
        for name in ("double", "cross_division"):
            if name in shorthand:
                raise ValidationError(f"fixtures already fix the schedule; drop {name}.")
        if matchups is not None:
            raise ValidationError("fixtures already fix the schedule; drop matchups.")
        if calendar is not None and calendar != calendar.for_fixtures():
            raise ValidationError(
                "fixtures already fix the schedule; the calendar can only set per_round and label."
            )
        _validate_fixtures(
            fixtures, participants, per_round=calendar.per_round if calendar else 1
        )
    rules = matchups or _as_matchups(double, cross_division, intra_division, division_count)

    by_id = {p.id: p for p in participants}
    conference_of = _conference_of(conferences, division_count)
    levels = division_levels(tiered, conferences, division_count)
    if isinstance(divisions, int):
        rosters = _deal(participants, levels)
    else:
        rosters = [
            [by_id[pid] for pid in group]
            for group in _explicit_rosters(
                divisions, participants, rules.division != 0 and not rules.between
            )
        ]
    ids = [[p.id for p in roster] for roster in rosters]
    division_of = {pid: d for d, roster in enumerate(ids) for pid in roster}
    if conferences is None and rules.conference:
        raise ValidationError("Matchups.conference needs conferences to say which divisions share one.")
    if fixtures is None:
        fixtures_made = _generated_fixtures(
            ids, conference_of, levels, rules, calendar or Calendar(), homes == "balanced"
        )
    else:
        fixtures_made = fixtures

    config: dict[str, Any] = {"double": double, "best_of": best_of, "divisions": ids}
    if explicit:
        # The rosters themselves are already in config; this says to keep them on a rebuild
        # rather than re-deal them by seed.
        config["explicit_divisions"] = True
    if conferences is not None:
        config["conferences"] = [
            [d for d, c in enumerate(conference_of) if c == group]
            for group in range(max(conference_of) + 1)
        ]
    if tiered:
        config["tiered"] = True
    if rank_by != "total":
        config["rank_by"] = rank_by
    if not intra_division:
        config["intra_division"] = False
    if fixtures is not None:
        # A flag, not the fixture list: the matches *are* the schedule, and a second copy could
        # drift from them. `_rebuild_league` reads this and recovers the fixtures from the board.
        config["manual_schedule"] = True
    if tiebreakers is not None:
        config["tiebreakers"] = serialize_tiebreakers(tiebreakers)
    if points is not None:
        config["points_system"] = points
    if cross_division is not None:
        config["cross_division"] = cross_division
    if matchups is not None:
        config["matchups"] = matchups
    if calendar is not None:
        config["calendar"] = calendar
    if homes != "balanced":
        config["homes"] = homes

    matches = _build_round_matches(label_divisions(fixtures_made, division_of), best_of, IdGen())
    bracket = Bracket(
        format="league",
        state=BracketState.coerce(state),
        participants=copy.deepcopy(list(participants)),
        matches=matches,
        rounds=rounds_for(matches, config),
        config=config,
    )
    settle_initial(bracket)
    record(bracket, "generate_league", audit=audit)
    return bracket


def label_divisions(
    fixtures: list[list[tuple[Any, Any]]], division_of: dict[Any, int]
) -> list[list[tuple[Any, Any, int | None]]]:
    """Each match with its teams' division, or ``None`` when they are in different ones."""
    return [
        [
            (home, away, division_of[home] if division_of[home] == division_of[away] else None)
            for home, away in played
        ]
        for played in fixtures
    ]


def league_divisions(bracket: Bracket) -> list[list[Any]]:
    """The roster (participant ids) of each division, in division order."""
    rosters = bracket.config.get("divisions")
    if rosters:
        return [list(r) for r in rosters]
    return [[p.id for p in bracket.participants]]


def division_standings(bracket: Bracket, division: int) -> list[Standing]:
    """The standings table for one division (its teams ranked by their full record)."""
    rosters = league_divisions(bracket)
    if not 0 <= division < len(rosters):
        raise ValidationError(f"No division {division} (league has {len(rosters)}).")
    return get_standings(bracket, rosters[division])


def league_conferences(bracket: Bracket) -> list[list[int]]:
    """The division numbers in each conference. Empty for a league without conferences."""
    return [list(group) for group in bracket.config.get("conferences") or []]


def conference_standings(bracket: Bracket, conference: int) -> list[Standing]:
    """The standings table for one conference: all its divisions' teams, by their full record."""
    groups = league_conferences(bracket)
    if not 0 <= conference < len(groups):
        raise ValidationError(f"No conference {conference} (league has {len(groups)}).")
    rosters = league_divisions(bracket)
    return get_standings(bracket, [pid for d in groups[conference] for pid in rosters[d]])


def league_levels(bracket: Bracket) -> list[int]:
    """Each division's level, 0 being the top. All 0 unless the league is ``tiered``."""
    config = bracket.config
    count = len(league_divisions(bracket))
    return division_levels(bool(config.get("tiered")), config.get("conferences"), count)


def league_places(bracket: Bracket) -> dict[Any, int]:
    """Each team's place in order of strength going into the season, from 1.

    Equal divisions each have a 1st. In a tiered league the second tier starts where the top one ends.
    """
    places = strength_places(league_divisions(bracket), league_levels(bracket))
    return {pid: place + 1 for pid, place in places.items()}


def league_schedule(bracket: Bracket) -> list[ScheduledRound]:
    """A read-model of the season: rounds, each with its fixtures (home/away/division).

    Assembled from the matches and their schedule metadata, which is convenient for UIs, without
    storing a second copy. The TO's edits to ``home_id``/``away_id`` are reflected.
    """
    names = {r.number: r.name for r in bracket.rounds}
    by_round: dict[int, list[Fixture]] = {}
    for m in bracket.matches:
        by_round.setdefault(m.round_number, []).append(
            Fixture(
                match_id=m.id,
                home_id=m.metadata.get("home_id", m.participant1_id),
                away_id=m.metadata.get("away_id", m.participant2_id),
                division=m.metadata.get("division"),
            )
        )
    return [
        ScheduledRound(number=n, fixtures=by_round[n], name=names.get(n, f"Round {n}"))
        for n in sorted(by_round)
    ]


def reverse_fixtures(league: Bracket, last: Bracket) -> None:
    """Play ``last``'s season again in the same order with the venues swapped, in place.

    For the second half of a split season, so that over the year everyone hosts everyone they meet
    as often as they visit. Nothing changes unless both have exactly the same matches to play, which
    they don't if somebody left or the first half's fixtures were redrawn.
    """
    played = [[(away, home) for home, away in r] for r in recover_fixtures(last)]

    def meetings(fixtures: list[list[tuple[Any, Any]]]) -> Counter[frozenset[Any]]:
        return Counter(frozenset(match) for r in fixtures for match in r)

    if meetings(played) != meetings(recover_fixtures(league)):
        return
    division_of = {pid: d for d, ids in enumerate(league_divisions(league)) for pid in ids}
    best_of = league.config.get("best_of", 1)
    league.matches = _build_round_matches(label_divisions(played, division_of), best_of, IdGen())
    league.rounds = rounds_for(league.matches, league.config)
    league.config["rearranged"] = True  # so a rebuild keeps this order
    settle_initial(league)


def recover_fixtures(bracket: Bracket) -> list[list[tuple[Any, Any]]]:
    """Read a league's schedule back off its matches, as generate_league's fixtures shape.

    A round with no matches comes back empty, so an off round stays where it was.
    """
    out: list[list[tuple[Any, Any]]] = [
        [] for _ in range(max((m.round_number for m in bracket.matches), default=0))
    ]
    for m in bracket.matches:
        out[m.round_number - 1].append((m.participant1_id, m.participant2_id))
    return out
