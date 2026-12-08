from __future__ import annotations

import copy
import random
from dataclasses import dataclass
from typing import Any

from ..advancement.engine import PLAYED_RESULTS, settle_initial
from ..errors import BracketStateError, ValidationError
from ..events import record
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.cross_division import PAIRINGS, CrossDivision
from ..models.enums import BracketSide, BracketState
from ..models.match import Match
from ..models.participant import Participant
from ..models.points import PointsSystem
from ..models.round import Round
from ..models.standing import Standing
from ..naming.round_names import matchweek_round_name
from ..seeding.pool_seeding import snake_pool_assignment
from ..tiebreakers.base import Tiebreaker
from ..tiebreakers.standings import get_standings, serialize_tiebreakers
from ..utils.validation import validate_participants
from .base import IdGen, make_match
from .round_robin import circle_method_rounds

__all__ = [
    "generate_league",
    "with_fixtures",
    "league_divisions",
    "division_standings",
    "league_schedule",
    "Matchweek",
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
class Matchweek:
    number: int
    fixtures: list[Fixture]


def _assign_home(a: Any, b: Any, home_counts: dict[Any, int], parity: int = 0) -> tuple[Any, Any]:
    """Host the game with whichever team has hosted fewer so far (best-effort balance)."""
    if home_counts[a] < home_counts[b] or (home_counts[a] == home_counts[b] and parity % 2 == 0):
        home, away = a, b
    else:
        home, away = b, a
    home_counts[home] += 1
    return home, away


def _division_schedule(
    ids: list[Any], double: bool, home_counts: dict[Any, int]
) -> list[list[tuple[Any, Any]]]:
    """One division's schedule: a list of matchweeks, each a list of ``(home_id, away_id)``.

    The first leg assigns venues greedily. A double round-robin appends a mirrored second leg
    with venues swapped, which makes every team's home/away split exactly even.
    """
    leg1: list[list[tuple[Any, Any]]] = []
    for r_index, pairings in enumerate(circle_method_rounds(ids)):
        fixtures: list[tuple[Any, Any]] = []
        for position, (a, b) in enumerate(pairings):
            if a is None or b is None:
                continue  # the resting team this matchweek (odd field)
            fixtures.append(_assign_home(a, b, home_counts, r_index + position))
        leg1.append(fixtures)
    if not double:
        return leg1
    leg2 = [[(away, home) for home, away in week] for week in leg1]
    return leg1 + leg2


def _cross_pairings(
    rosters: list[list[Any]], cross: CrossDivision, rng: random.Random
) -> list[tuple[Any, Any]]:
    """Distinct inter-division pairings giving each team ~``games_per_team`` opponents (best-effort).

    ``balanced`` prefers same-rank opponents, ``top_seed_favored`` prefers dissimilar ranks (so top
    seeds are steered apart), ``random`` shuffles, ``round_robin`` plays every other-division team.
    """
    division_of: dict[Any, int] = {}
    rank_of: dict[Any, int] = {}
    all_ids: list[Any] = []
    for d, roster in enumerate(rosters):
        for rank, pid in enumerate(roster):
            division_of[pid] = d
            rank_of[pid] = rank
            all_ids.append(pid)

    if cross.pairing == "round_robin":
        return [
            (a, b)
            for i, a in enumerate(all_ids)
            for b in all_ids[i + 1 :]
            if division_of[a] != division_of[b]
        ]

    def preference(pid: Any) -> list[Any]:
        others = [o for o in all_ids if division_of[o] != division_of[pid]]
        if cross.pairing == "balanced":
            others.sort(key=lambda o: (abs(rank_of[o] - rank_of[pid]), division_of[o], rank_of[o]))
        elif cross.pairing == "top_seed_favored":
            others.sort(key=lambda o: (-abs(rank_of[o] - rank_of[pid]), rank_of[o], division_of[o]))
        else:  # random
            rng.shuffle(others)
        return others

    prefs = {pid: preference(pid) for pid in all_ids}
    target = dict.fromkeys(all_ids, cross.games_per_team)
    degree = dict.fromkeys(all_ids, 0)
    used: set[frozenset[Any]] = set()
    pairings: list[tuple[Any, Any]] = []

    while True:
        needy = [pid for pid in all_ids if degree[pid] < target[pid]]
        if not needy:
            break
        needy.sort(key=lambda pid: (-(target[pid] - degree[pid]), rank_of[pid]))
        progressed = False
        for pid in needy:
            opp = next(
                (
                    o
                    for o in prefs[pid]
                    if degree[o] < target[o] and frozenset((pid, o)) not in used
                ),
                None,
            )
            if opp is not None:
                used.add(frozenset((pid, opp)))
                degree[pid] += 1
                degree[opp] += 1
                pairings.append((pid, opp))
                progressed = True
                break
        if not progressed:
            break  # remaining needs are infeasible (best-effort)
    return pairings


def _bipartite_weeks(
    first: list[Any], second: list[Any], home_counts: dict[Any, int], repeat: bool
) -> list[list[tuple[Any, Any]]]:
    """Every member of one group against every member of the other, in the fewest matchweeks.

    A rotation: in week ``r`` the ``i``-th of the smaller group meets the ``(i + r)``-th of the
    larger, so it takes exactly as many weeks as the larger group has members (three for Triple
    Play's two sides of three), and nobody plays twice in a week. ``repeat`` appends a mirrored
    second leg with venues swapped.
    """
    small, large = (first, second) if len(first) <= len(second) else (second, first)
    weeks: list[list[tuple[Any, Any]]] = []
    for r in range(len(large)):
        weeks.append(
            [
                _assign_home(a, large[(i + r) % len(large)], home_counts, r + i)
                for i, a in enumerate(small)
            ]
        )
    if repeat:
        weeks += [[(away, home) for home, away in week] for week in weeks]
    return weeks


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
    offset: int = 0,
) -> None:
    """Check a TO-supplied schedule is playable. Repeat pairings across weeks are legal (a leg).

    ``offset`` is the matchweek the first supplied week lands on, minus one, so a tail rebuild
    (:func:`with_fixtures`) reports the matchweek the TO actually typed rather than always ``1``.
    """
    known = {p.id for p in participants}
    if not fixtures:
        raise ValidationError("fixtures must contain at least one matchweek.")
    for week_index, week in enumerate(fixtures):
        number = week_index + 1 + offset
        seen: set[Any] = set()
        for pair in week:
            if len(pair) != 2:
                raise ValidationError(
                    f"Matchweek {number}: each fixture must be a (home_id, away_id) pair."
                )
            home, away = pair
            unknown = {home, away} - known
            if unknown:
                raise ValidationError(
                    f"Matchweek {number}: no such participant "
                    f"{', '.join(repr(u) for u in sorted(unknown, key=repr))}."
                )
            if home == away:
                raise ValidationError(f"Matchweek {number}: {home!r} cannot host itself.")
            clash = {home, away} & seen
            if clash:
                raise ValidationError(
                    f"Matchweek {number}: "
                    f"{', '.join(repr(c) for c in sorted(clash, key=repr))} plays twice."
                )
            seen |= {home, away}


def _same_div(division_of: dict[Any, int], home: Any, away: Any) -> bool:
    return division_of[home] == division_of[away]


def _schedule_into_weeks(
    fixtures: list[tuple[Any, Any]],
) -> list[list[tuple[Any, Any]]]:
    """Greedily colour fixtures into matchweeks so no team plays twice in a week."""
    weeks: list[list[tuple[Any, Any]]] = []
    busy: list[set[Any]] = []
    for home, away in fixtures:
        placed = False
        for w, taken in enumerate(busy):
            if home not in taken and away not in taken:
                weeks[w].append((home, away))
                taken |= {home, away}
                placed = True
                break
        if not placed:
            weeks.append([(home, away)])
            busy.append({home, away})
    return weeks


def _matchweek_of(m: Match) -> int:
    """The matchweek a match sits in. Metadata wins, as in every other league read-model."""
    return int(m.metadata.get("matchweek", m.round_number))


def _build_week_matches(
    week_fixtures: list[list[tuple[Any, Any, int | None]]],
    best_of: int,
    id_gen: IdGen,
    first_week: int = 1,
) -> list[Match]:
    """Build the matches for a run of consecutive matchweeks starting at ``first_week``."""
    matches: list[Match] = []
    for week_index, week_pairs in enumerate(week_fixtures):
        week = week_index + first_week
        for home, away, division in week_pairs:
            m = make_match(
                id_gen(),
                week,
                BracketSide.WINNERS,
                participant1_id=home,
                participant2_id=away,
                metadata={
                    "matchweek": week,
                    "home_id": home,
                    "away_id": away,
                    "division": division,
                },
            )
            m.best_of = best_of
            matches.append(m)
    return matches


def _rounds_for(matches: list[Match], best_of: int) -> list[Round]:
    """Derive the rounds from the matches, so the two cannot disagree about the season's shape.

    Round names carry "(Final)" on the last matchweek, so they depend on the total — which means
    they must be rebuilt whenever the season's length changes, not carried over.
    """
    by_week: dict[int, list[int]] = {}
    for m in matches:
        by_week.setdefault(_matchweek_of(m), []).append(m.id)
    total = max(by_week, default=0)
    return [
        Round(
            number=week,
            bracket_side=BracketSide.WINNERS,
            match_ids=by_week[week],
            name=matchweek_round_name(week, total),
            best_of=best_of if best_of > 1 else None,
        )
        for week in sorted(by_week)
    ]


def generate_league(
    participants: list[Participant],
    *,
    divisions: int | list[list[Any]] = 1,
    double: bool = False,
    best_of: int = 1,
    points: PointsSystem | None = None,
    cross_division: CrossDivision | None = None,
    tiebreakers: list[Tiebreaker] | None = None,
    fixtures: list[list[tuple[Any, Any]]] | None = None,
    state: BracketState = BracketState.PUBLISHED,
    audit: Audit | None = None,
    intra_division: bool = True,
) -> Bracket:
    """Generate a league: one or more divisions each playing a full intra-division round-robin.

    With ``divisions=1`` it is a single league table. With ``divisions>1`` teams are snake-seeded
    into divisions, each division plays a full intra-division round-robin, and the divisions run
    in parallel matchweeks. ``cross_division`` layers inter-division games on top into extra
    matchweeks. Everything lives in **one** bracket; per-division tables come from
    :func:`division_standings`, the overall table from ``get_standings``. ``double=True`` is a
    home/away double round-robin (every pairing twice with venues swapped).

    ``fixtures`` hands the schedule to the TO: a list of matchweeks, each a list of
    ``(home_id, away_id)``. It replaces the generated schedule outright — so it is incompatible
    with ``double`` / ``cross_division``, which exist to *generate* fixtures — and is the escape
    hatch for constraints this library does not model (venue availability, no three consecutive
    home games, derby spacing): solve them yourself and hand in the result. ``divisions`` still
    applies, labelling each fixture by its participants' divisions (``None`` when they differ).

    ``divisions`` is a count (teams snake-seeded into that many divisions) or the divisions
    themselves, as lists of participant ids, when the organizer picks them: the two sides of a
    Triple Play night, regions, or teams kept apart. ``intra_division=False`` drops the games
    *within* each division, leaving only the cross-division games, so with
    ``cross_division=CrossDivision(pairing="round_robin")`` every member of one group plays every
    member of the others and nobody plays their own side. Two sides of three play their nine
    games over three matchweeks.

    Each match carries schedule metadata the engine never reads (``matchweek``, ``home_id``,
    ``away_id``, ``division`` — ``None`` for a cross-division game); the TO may edit it freely.
    Standings rank by record, or by points when a ``PointsSystem`` is given. An even ``best_of``
    requires a draws-enabled points system.
    """
    validate_participants(participants)
    explicit = not isinstance(divisions, int)
    if not explicit:
        assert isinstance(divisions, int)
        if divisions < 1:
            raise ValidationError("divisions must be a positive integer.")
        if divisions > len(participants) // 2:
            raise ValidationError("Each division needs at least two teams.")
    division_count = len(divisions) if not isinstance(divisions, int) else divisions
    if not intra_division and cross_division is None and fixtures is None:
        raise ValidationError(
            "intra_division=False leaves only cross-division games, so it needs a "
            "cross_division (CrossDivision(pairing='round_robin') plays every other side)."
        )
    if best_of < 1:
        raise ValidationError("best_of must be a positive integer.")
    if best_of % 2 == 0 and (points is None or not points.draws_allowed):
        raise ValidationError(
            "An even best_of needs a PointsSystem(draws_allowed=True) (a level series draws)."
        )
    if cross_division is not None:
        if division_count < 2:
            raise ValidationError("cross_division needs at least two divisions.")
        if cross_division.pairing not in PAIRINGS:
            raise ValidationError(f"cross_division.pairing must be one of {sorted(PAIRINGS)}.")
        if cross_division.pairing != "round_robin" and cross_division.games_per_team < 1:
            raise ValidationError("cross_division.games_per_team must be >= 1.")
    if fixtures is not None:
        # Both generate fixtures, which a supplied schedule replaces — honouring one would mean
        # silently overriding the other, so refuse rather than pick.
        if double:
            raise ValidationError("fixtures already fix the schedule; drop double=True.")
        if cross_division is not None:
            raise ValidationError("fixtures already fix the schedule; drop cross_division.")
        _validate_fixtures(fixtures, participants)

    by_id = {p.id: p for p in participants}
    if isinstance(divisions, int):
        rosters = snake_pool_assignment(participants, divisions)
    else:
        rosters = [
            [by_id[pid] for pid in group]
            for group in _explicit_rosters(divisions, participants, intra_division)
        ]
    division_of = {p.id: d for d, roster in enumerate(rosters) for p in roster}

    # Unified matchweeks: each entry is a list of (home_id, away_id, division | None-for-cross).
    week_fixtures: list[list[tuple[Any, Any, int | None]]] = []

    if fixtures is not None:
        for supplied in fixtures:
            # A fixture whose teams sit in different divisions is a cross-division game.
            week_fixtures.append(
                [
                    (home, away, division_of[home] if _same_div(division_of, home, away) else None)
                    for home, away in supplied
                ]
            )
    else:
        home_counts: dict[Any, int] = {p.id: 0 for p in participants}
        division_schedules = [
            _division_schedule([p.id for p in roster], double, home_counts) if intra_division else []
            for roster in rosters
        ]
        intra_total = max((len(s) for s in division_schedules), default=0)

        for week_index in range(intra_total):
            week_pairs: list[tuple[Any, Any, int | None]] = []
            for div_index, sched in enumerate(division_schedules):
                if week_index < len(sched):
                    week_pairs.extend((home, away, div_index) for home, away in sched[week_index])
            week_fixtures.append(week_pairs)

        if cross_division is not None:
            ids = [[p.id for p in roster] for roster in rosters]
            if cross_division.pairing == "round_robin" and len(ids) == 2:
                cross_weeks = _bipartite_weeks(
                    ids[0], ids[1], home_counts, cross_division.repeat_home_away
                )
            else:
                rng = random.Random(cross_division.seed)
                cross_fixtures: list[tuple[Any, Any]] = []
                for a, b in _cross_pairings(ids, cross_division, rng):
                    home, away = _assign_home(a, b, home_counts)
                    cross_fixtures.append((home, away))
                    if cross_division.repeat_home_away:
                        cross_fixtures.append((away, home))
                cross_weeks = _schedule_into_weeks(cross_fixtures)
            for cross_week in cross_weeks:
                week_fixtures.append([(home, away, None) for home, away in cross_week])

    matches = _build_week_matches(week_fixtures, best_of, IdGen())
    rounds = _rounds_for(matches, best_of)

    config: dict[str, Any] = {
        "double": double,
        "best_of": best_of,
        "divisions": [[p.id for p in roster] for roster in rosters],
    }
    if explicit:
        # The rosters themselves are already in config; this says to keep them on a rebuild
        # rather than re-deal them by seed.
        config["explicit_divisions"] = True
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

    bracket = Bracket(
        format="league",
        state=state,
        participants=copy.deepcopy(list(participants)),
        matches=matches,
        rounds=rounds,
        config=config,
    )
    settle_initial(bracket)
    record(bracket, "generate_league", audit=audit)
    return bracket


def with_fixtures(
    league: Bracket,
    fixtures: list[list[tuple[Any, Any]]],
    *,
    from_matchweek: int = 1,
    audit: Audit | None = None,
) -> Bracket:
    """Replace a league's schedule from ``from_matchweek`` onward with a TO-supplied one.

    The other league transforms regenerate the whole season, so they are start-of-season only.
    This one freezes every matchweek *before* ``from_matchweek`` — results and all — and
    rebuilds only the tail. That makes it the **mid-season** primitive: after a withdrawal, a
    postponement pile-up, or any constraint this library does not model, the TO solves the rest
    of the season themselves and hands it in.

    ``fixtures`` takes ``generate_league``'s shape — a list of matchweeks, each a list of
    ``(home_id, away_id)`` — and its first week becomes ``from_matchweek``. The league keeps its
    divisions, points system, tiebreakers and best-of, and each new fixture is labelled by its
    participants' divisions (``None`` when they differ), exactly as a generated one would be.

    Raises if any match at ``from_matchweek`` or later has a result: somebody played that game,
    and discarding it is not this transform's call to make. Unwind it first.
    """
    if league.format != "league":
        raise ValidationError("with_fixtures applies only to a league bracket.")
    if from_matchweek < 1:
        raise ValidationError("Matchweeks are 1-indexed; from_matchweek must be >= 1.")

    last_week = max((_matchweek_of(m) for m in league.matches), default=0)
    if from_matchweek > last_week + 1:
        raise ValidationError(
            f"from_matchweek={from_matchweek} would leave matchweeks "
            f"{last_week + 1}..{from_matchweek - 1} empty; the season ends at {last_week}."
        )

    _validate_fixtures(fixtures, league.participants, offset=from_matchweek - 1)

    played = sorted(
        m.id
        for m in league.matches
        if _matchweek_of(m) >= from_matchweek and m.advancement_type in PLAYED_RESULTS
    )
    if played:
        raise BracketStateError(
            f"Matches {played} at matchweek {from_matchweek} or later already have results; "
            f"with_fixtures will not discard them. Unwind them first, or rebuild from a later "
            f"matchweek."
        )

    b = copy.deepcopy(league)
    rosters = league_divisions(b)
    division_of = {pid: d for d, roster in enumerate(rosters) for pid in roster}
    best_of = int(b.config.get("best_of", 1))

    week_fixtures = [
        [
            (home, away, division_of[home] if _same_div(division_of, home, away) else None)
            for home, away in supplied
        ]
        for supplied in fixtures
    ]
    # Fresh ids, never recycled from the dropped tail: a caller holding a match id from the old
    # schedule should get a lookup failure, not a different fixture wearing the same number.
    id_gen = IdGen(start=max((m.id for m in b.matches), default=0) + 1)

    kept = [m for m in b.matches if _matchweek_of(m) < from_matchweek]
    b.matches = kept + _build_week_matches(week_fixtures, best_of, id_gen, from_matchweek)
    b.rounds = _rounds_for(b.matches, best_of)

    # The board is no longer something `double` / `cross_division` describe, and config must keep
    # describing the board — a rebuild reading a stale flag would regenerate the wrong season.
    b.config["manual_schedule"] = True
    b.config["double"] = False
    b.config.pop("cross_division", None)

    settle_initial(b)
    record(b, "with_fixtures", data={"from_matchweek": from_matchweek}, audit=audit)
    return b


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


def league_schedule(bracket: Bracket) -> list[Matchweek]:
    """A read-model of the season: matchweeks, each with its fixtures (home/away/division).

    Assembled from the rounds and per-match schedule metadata — convenient for UIs — without
    storing a second copy. The TO's edits to ``matchweek``/``home_id``/``away_id`` are reflected.
    """
    by_week: dict[int, list[Fixture]] = {}
    for m in bracket.matches:
        week = int(m.metadata.get("matchweek", m.round_number))
        by_week.setdefault(week, []).append(
            Fixture(
                match_id=m.id,
                home_id=m.metadata.get("home_id", m.participant1_id),
                away_id=m.metadata.get("away_id", m.participant2_id),
                division=m.metadata.get("division"),
            )
        )
    return [Matchweek(number=week, fixtures=by_week[week]) for week in sorted(by_week)]
