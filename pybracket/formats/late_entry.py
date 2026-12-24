"""Late entry into a started round robin or league: the newcomer's fixtures, scheduled in place.

Both formats are fully scheduled up front, so a late entrant needs fixtures of their own: one
against every opponent they would have met (``times`` meetings in a round robin, two legs in a
double league). Rounds are ordinals, not dates, so the games go where they fit:

1. into a round nobody has played in yet, wherever both players are free that round, earliest
   first. In an odd round robin the player resting that round holds a bye match with an empty
   slot (it scores nothing); the newcomer fills that slot, so the rest becomes their game and
   keeps its match id;
2. otherwise into new rounds appended after the last one, one newcomer game per round, since a
   player cannot play twice in a round.

Nothing already scheduled moves, so no result and no match id changes. Played rounds are never
used: a game slotted into a finished matchweek would rewrite what that week was.
"""

from __future__ import annotations

from typing import Any

from ..errors import ValidationError
from ..models.bracket import Bracket
from ..models.enums import AdvancementType, BracketSide, MatchStatus
from ..models.match import Match
from ..models.participant import Participant
from ..models.round import Round
from ..models.series import apply_series, series_for
from ..naming.round_names import round_robin_round_name
from .base import make_match

__all__ = ["move_clashes", "schedule_late_entrant"]


def schedule_late_entrant(
    b: Bracket, newcomer: Participant, division: int | None
) -> tuple[list[int], int | None]:
    """Give ``newcomer`` (already in ``b.participants``) their fixtures, in place.

    Returns the new match ids and, for a league, the division they joined.
    """
    if b.format == "league":
        joined, opponents = _league_opponents(b, newcomer.id, division)
    else:
        if division is not None:
            raise ValidationError("division= applies to a league; a round robin has none.")
        joined = None
        others = [p.id for p in b.participants if p.id != newcomer.id and not p.withdrawn]
        opponents = others * int(b.config.get("times", 1))
    if not opponents:
        raise ValidationError("There is nobody left for the late entrant to play.")

    week_of = _round_key(b)
    busy: dict[int, set[Any]] = {}
    started: set[int] = set()
    rests: dict[tuple[int, Any], Match] = {}
    for m in b.matches:
        r = week_of(m)
        if _is_rest(b, m):
            rests[(r, m.winner_id)] = m
            continue
        if m.status is not MatchStatus.NOT_NEEDED:
            busy.setdefault(r, set()).update(
                x for x in (m.participant1_id, m.participant2_id) if x is not None
            )
        if m.advancement_type in (AdvancementType.RESULT, AdvancementType.DRAW) or m.games:
            # Somebody played in this round. A forfeit alone does not count: a withdrawal
            # settles every round the leaver had left, and those are exactly the slots a
            # late entrant taking their place should fill.
            started.add(r)
    last = max(busy, default=0)

    next_id = max((m.id for m in b.matches), default=0) + 1
    home_count = _home_counts(b)
    meetings: dict[Any, int] = {}
    new_ids: list[int] = []
    for opponent in opponents:
        meetings[opponent] = meetings.get(opponent, 0) + 1
        slot = next(
            (
                r
                for r in range(1, last + 1)
                if r not in started
                and newcomer.id not in busy.get(r, set())
                and opponent not in busy.get(r, set())
            ),
            None,
        )
        if slot is None:
            last += 1
            slot = last
        busy.setdefault(slot, set()).update({newcomer.id, opponent})
        rest = rests.pop((slot, opponent), None)
        if rest is not None:
            _fill_rest(rest, newcomer.id)
            new_ids.append(rest.id)
            continue
        m = _fixture(b, next_id, slot, newcomer.id, opponent, meetings[opponent], home_count, joined)
        b.matches.append(m)
        new_ids.append(m.id)
        next_id += 1

    _rebuild_rounds(b)
    return new_ids, joined


def move_clashes(b: Bracket, restored: list[int]) -> list[int]:
    """Give a restored match another round where one of its players has since been booked.

    While somebody is away, a late entrant can be given their slot. If they come back, their match
    goes to the first round nobody has played in where both players are free, or to a new one.
    Returns the matches moved.
    """
    week_of = _round_key(b)
    moved: list[int] = []
    for m in [m for m in b.matches if m.id in set(restored)]:
        pair = {m.participant1_id, m.participant2_id}
        busy: dict[int, set[Any]] = {}
        started: set[int] = set()
        for other in b.matches:
            if other is m or other.status is MatchStatus.NOT_NEEDED:
                continue
            r = week_of(other)
            busy.setdefault(r, set()).update((other.participant1_id, other.participant2_id))
            if other.advancement_type in (AdvancementType.RESULT, AdvancementType.DRAW) or (
                other.games
            ):
                started.add(r)
        if not pair & busy.get(week_of(m), set()):
            continue
        last = max(busy)
        to = next(
            (r for r in range(1, last + 1) if r not in started and not pair & busy.get(r, set())),
            last + 1,
        )
        m.round_number = to
        if "matchweek" in m.metadata:
            m.metadata["matchweek"] = to
        moved.append(m.id)
    if moved:
        _rebuild_rounds(b)
    return moved


def _is_rest(b: Bracket, m: Match) -> bool:
    """A round robin's structural bye: the rest marker of an odd field, which scores nothing."""
    return (
        b.format == "round_robin"
        and m.status is MatchStatus.BYE
        and m.bye_credit is None
        and (m.participant1_id is None) != (m.participant2_id is None)
    )


def _fill_rest(m: Match, newcomer: Any) -> None:
    """Turn a rest into the newcomer's game: fill the empty slot and reopen the match."""
    if m.participant1_id is None:
        m.participant1_id = newcomer
    else:
        m.participant2_id = newcomer
    m.winner_id = None
    m.loser_id = None
    m.advancement_type = None
    m.status = MatchStatus.PENDING  # settle_initial makes it READY


def _league_opponents(b: Bracket, pid: Any, division: int | None) -> tuple[int, list[Any]]:
    rosters: list[list[Any]] = b.config.get("divisions") or [[]]
    if division is None:
        # The smallest division (the last of equals), which is where snake seeding would have
        # dealt one more team.
        division = min(range(len(rosters)), key=lambda d: (len(rosters[d]), -d))
    if not 0 <= division < len(rosters):
        raise ValidationError(f"No division {division} (this league has {len(rosters)}).")
    if len(rosters) == 1 and not b.config.get("divisions"):
        b.config["divisions"] = [[p.id for p in b.participants if p.id != pid]]
        rosters = b.config["divisions"]
    rosters[division].append(pid)
    seed_of = {p.id: p.seed for p in b.participants}
    rosters[division].sort(key=lambda x: seed_of.get(x, 0))

    active = {p.id for p in b.participants if not p.withdrawn}
    cross = b.config.get("cross_division")
    across = cross is not None and cross.pairing == "round_robin"
    mates = [x for x in rosters[division] if x != pid and x in active]
    others = [x for d, r in enumerate(rosters) if d != division for x in r if x in active]
    opponents: list[Any] = []
    if b.config.get("intra_division", True):
        opponents += mates * (2 if b.config.get("double") else 1)
    if cross is not None and across:
        opponents += others * (2 if cross.repeat_home_away else 1)
    return division, opponents


def _round_key(b: Bracket) -> Any:
    if b.format == "league":
        return lambda m: int(m.metadata.get("matchweek", m.round_number))
    return lambda m: m.round_number


def _home_counts(b: Bracket) -> dict[Any, int]:
    counts: dict[Any, int] = {}
    for m in b.matches:
        home = m.metadata.get("home_id", m.participant1_id)
        if home is not None:
            counts[home] = counts.get(home, 0) + 1
    return counts


def _fixture(
    b: Bracket,
    match_id: int,
    round_number: int,
    newcomer: Any,
    opponent: Any,
    meeting: int,
    home_count: dict[Any, int],
    division: int | None,
) -> Match:
    if b.format == "league":
        # A second meeting swaps venues; a first goes to whichever side has hosted less.
        if meeting % 2 == 0:
            home, away = opponent, newcomer
        elif home_count.get(newcomer, 0) <= home_count.get(opponent, 0):
            home, away = newcomer, opponent
        else:
            home, away = opponent, newcomer
        home_count[home] = home_count.get(home, 0) + 1
        rosters = b.config.get("divisions") or []
        same = any(newcomer in r and opponent in r for r in rosters)
        m = make_match(
            match_id,
            round_number,
            BracketSide.WINNERS,
            participant1_id=home,
            participant2_id=away,
            metadata={
                "matchweek": round_number,
                "home_id": home,
                "away_id": away,
                "division": division if same else None,
            },
        )
        m.best_of = int(b.config.get("best_of", 1))
    else:
        first, second = (opponent, newcomer) if meeting % 2 == 1 else (newcomer, opponent)
        m = make_match(match_id, round_number, BracketSide.WINNERS, first, second)
    series = series_for(b.config, m)
    if series is not None:
        apply_series(m, series)
    return m


def _rebuild_rounds(b: Bracket) -> None:
    """Rounds follow the matches. Names carry "Final" on the last, so they are all renamed."""
    if b.format == "league":
        from .league import _rounds_for

        b.rounds = _rounds_for(b.matches, int(b.config.get("best_of", 1)))
        return
    by_round: dict[int, list[int]] = {}
    for m in b.matches:
        by_round.setdefault(m.round_number, []).append(m.id)
    existing = {r.number: r for r in b.rounds}
    total = max(by_round, default=0)
    b.rounds = [
        Round(
            number=n,
            bracket_side=BracketSide.WINNERS,
            match_ids=by_round[n],
            name=round_robin_round_name(n, total),
            best_of=existing[n].best_of if n in existing else None,
        )
        for n in sorted(by_round)
    ]
