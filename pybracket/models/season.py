"""What an organizer can ask of a league season: who plays whom, and when."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields, replace
from typing import Any, TypeVar

from ..errors import ValidationError

__all__ = ["Pick", "Matchups", "Calendar"]

T = TypeVar("T")

PICKS = ("closest", "even", "apart", "random", "tiers")
INTERLEAGUE = ("spread", "start", "end", "mixed")


def _choice(value: str, allowed: tuple[str, ...], what: str) -> None:
    if value not in allowed:
        raise ValidationError(f"{what} must be one of {', '.join(map(repr, allowed))}, not {value!r}.")


@dataclass(frozen=True)
class Pick:
    """Play ``count`` of a group of opponents, ``times`` each, instead of all of them.

    ``by`` says which ones:

    - ``closest``: the ones who finished nearest you. Two from another division is your equal there
      and then a team one place above or below. Finishing places are the seeds, so seed a new
      season from the last one's table.
    - ``even``: whichever make every team's opponents about equally strong overall.
    - ``apart``: the strong play the weak.
    - ``random``: drawn, the same way every time for the same ``Matchups.seed``.
    - ``tiers``: the same number from each of ``tiers`` strength tiers, as in the Champions League.

    ``within`` rules out anyone more than that many places away from you.
    """

    count: int
    by: str = "closest"
    times: int = 1
    within: int | None = None
    tiers: int | None = None

    def __post_init__(self) -> None:
        _choice(self.by, PICKS, "Pick.by")
        if self.count < 1 or self.times < 1:
            raise ValidationError("Pick.count and Pick.times must be at least 1.")
        if self.within is not None and self.within < 0:
            raise ValidationError("Pick.within can't be negative.")
        if (self.tiers is not None) != (self.by == "tiers"):
            raise ValidationError("Pick.tiers goes with by='tiers', and only with it.")
        if self.tiers is not None and (self.tiers < 1 or self.count % self.tiers):
            raise ValidationError(
                f"{self.count} opponents can't be split evenly over {self.tiers} tiers."
            )

    def to_spec(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "by": self.by,
            "times": self.times,
            "within": self.within,
            "tiers": self.tiers,
        }


def _rule(value: Any, what: str) -> int | Pick:
    if isinstance(value, Mapping):
        return Pick(**value)
    if isinstance(value, Pick):
        return value
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError(f"{what} must be a number of meetings (0 or more) or a Pick.")
    return value


def _between(value: Any) -> tuple[tuple[int, int, int | Pick], ...]:
    """``{(first, second): rule}``, or the ``[first, second, rule]`` lists JSON carries it as."""
    listed = [(*k, v) for k, v in value.items()] if isinstance(value, Mapping) else list(value)
    out: list[tuple[int, int, int | Pick]] = []
    for entry in listed:
        if len(entry) != 3 or any(isinstance(d, bool) or not isinstance(d, int) for d in entry[:2]):
            raise ValidationError(
                "Matchups.between takes {(division, division): rule}, with divisions numbered from 0."
            )
        first, second, rule = entry
        if {first, second} in [{a, b} for a, b, _ in out]:
            raise ValidationError(f"Matchups.between covers divisions {first} and {second} twice.")
        out.append((first, second, _rule(rule, "Each rule in Matchups.between")))
    return tuple(out)


def _exactly(value: Any) -> tuple[tuple[Any, Any, int], ...]:
    """``{(team, team): times}``, or the ``[team, team, times]`` lists JSON carries it as."""
    listed = [(*k, v) for k, v in value.items()] if isinstance(value, Mapping) else list(value)
    out = tuple(tuple(entry) for entry in listed)
    for entry in out:
        if len(entry) != 3 or entry[0] == entry[1]:
            raise ValidationError("Matchups.exactly takes {(team, team): times}, two different teams.")
        if isinstance(entry[2], bool) or not isinstance(entry[2], int) or entry[2] < 0:
            raise ValidationError("Matchups.exactly: the number of meetings must be 0 or more.")
    seen: set[frozenset[Any]] = set()
    for a, b, _ in out:
        if frozenset((a, b)) in seen:
            raise ValidationError(f"Matchups.exactly lists {a!r} and {b!r} twice.")
        seen.add(frozenset((a, b)))
    return out


def _pairs(value: Iterable[Any], what: str) -> tuple[tuple[Any, Any], ...]:
    out = tuple(tuple(pair) for pair in value)
    if any(len(pair) != 2 or pair[0] == pair[1] for pair in out):
        raise ValidationError(f"{what} takes pairs of two different teams.")
    return out


@dataclass(frozen=True)
class Matchups:
    """Who plays whom, and how often.

    ``division``, ``conference`` and ``others`` cover your own division, the rest of your
    conference, and everyone else. Each is a number of meetings with every one of them (``0`` for
    none), or a :class:`Pick` to play only some. With no divisions, everyone is in one, so
    ``division=2`` is a home and away league.

    ``matches`` sets how many matches everyone plays. Extra ones are added on top of the rules
    until it is reached: against other divisions first, equals first. If a full round robin is
    already more than that, everyone plays part of one, against evenly strong opponents.

    ``between`` gives chosen divisions a rule of their own, in place of the three above:
    ``{(0, 0): 3, (1, 1): 1, (0, 1): Pick(2)}`` has division 0 play itself three times, division 1
    itself once, and the two of them two matches a team. Divisions are numbered from 0. Where the
    two differ in size, a ``Pick`` counts for each team of the first one listed, and the second
    shares those matches out evenly.

    ``exactly`` sets how often two teams meet, whatever every other rule says:
    ``{(ann, bo): 4}``. With ``division=0`` and nothing else, it is the whole season, pair by pair.
    ``always`` lists pairs who meet at least once, and ``never`` pairs who don't meet at all.
    """

    division: int | Pick = 1
    conference: int | Pick = 0
    others: int | Pick = 0
    matches: int | None = None
    always: tuple[tuple[Any, Any], ...] = ()
    never: tuple[tuple[Any, Any], ...] = ()
    seed: int = 0
    between: tuple[tuple[int, int, int | Pick], ...] = ()
    exactly: tuple[tuple[Any, Any, int], ...] = ()

    def __post_init__(self) -> None:
        for name in ("division", "conference", "others"):
            object.__setattr__(self, name, _rule(getattr(self, name), f"Matchups.{name}"))
        for name in ("always", "never"):
            object.__setattr__(self, name, _pairs(getattr(self, name), f"Matchups.{name}"))
        object.__setattr__(self, "between", _between(self.between))
        object.__setattr__(self, "exactly", _exactly(self.exactly))
        if self.matches is not None and self.matches < 1:
            raise ValidationError("Matchups.matches must be at least 1.")
        never, always = ({frozenset(p) for p in pairs} for pairs in (self.never, self.always))
        for a, b, times in self.exactly:
            if frozenset((a, b)) in (never if times else always):
                raise ValidationError(
                    f"{a!r} and {b!r} can't meet exactly {times} times and "
                    f"{'never' if times else 'always'} meet."
                )
        both = {frozenset(p) for p in self.always} & {frozenset(p) for p in self.never}
        if both:
            raise ValidationError(f"{sorted(both.pop(), key=repr)!r} can't both always and never meet.")

    def to_spec(self) -> dict[str, Any]:
        def rule(value: int | Pick) -> Any:
            return value.to_spec() if isinstance(value, Pick) else value

        return {
            "division": rule(self.division),
            "conference": rule(self.conference),
            "others": rule(self.others),
            "matches": self.matches,
            "always": [list(pair) for pair in self.always],
            "never": [list(pair) for pair in self.never],
            "seed": self.seed,
            # Lists, not mappings: JSON has no pairs for keys, and would turn team ids into strings.
            "between": [[a, b, rule(value)] for a, b, value in self.between],
            "exactly": [list(entry) for entry in self.exactly],
        }

    def rule_for(self, first: int, second: int, same_conference: bool) -> tuple[Any, int | Pick]:
        """What decides matches between two divisions (or within one), and the rule itself.

        The first is the option's name, or the ``(first, second)`` it is listed under in ``between``.
        """
        for a, b, rule in self.between:
            if {a, b} == {first, second}:
                return (a, b), rule
        if first == second:
            return "division", self.division
        return ("conference", self.conference) if same_conference else ("others", self.others)

    @property
    def draws(self) -> bool:
        """Whether some opponents are chosen, rather than everyone in a group being played."""
        rules = (self.division, self.conference, self.others, *(rule for *_, rule in self.between))
        return self.matches is not None or any(isinstance(rule, Pick) for rule in rules)

    def only(self, ids: set[Any]) -> Matchups:
        """The same rules without the pairs that name somebody not in ``ids``."""
        return replace(
            self,
            always=tuple(p for p in self.always if ids.issuperset(p)),
            never=tuple(p for p in self.never if ids.issuperset(p)),
            exactly=tuple(e for e in self.exactly if ids.issuperset(e[:2])),
        )

    @classmethod
    def from_spec(cls, spec: Mapping[str, Any]) -> Matchups:
        return _build(cls, spec)


@dataclass(frozen=True)
class Calendar:
    """When the matches are played, in numbered rounds.

    A round is whatever stretch of time the league runs on: a week, a day, a night's game slot.
    ``label`` is what to call it, so ``label="Week"`` names them Week 1, Week 2 and so on.

    - ``rounds``: how long the season is. Left out, it is as short as it can be.
    - ``per_round``: the most matches one team plays in a round.
    - ``off_rounds``: rounds with nothing scheduled, for a break or to catch up.
    - ``interleague``: where matches between divisions go. They get rounds of their own, ``spread``
      through the season, at the ``start`` or the ``end``, or in the rounds you list. ``mixed``
      puts them anywhere.
    - ``unavailable``: rounds a team can't play, as ``{team: [rounds]}``.
    - ``fixed``: matches that must be in a given round, as ``(round, home, away)``.
    - ``rematch_gap``: at least this many rounds from one meeting of two teams to the next.
    - ``open``: no rounds at all. Every match is open from the start, to be played by a deadline
      you set.

    ``rounds``, ``per_round``, ``off_rounds``, ``unavailable`` and ``fixed`` always hold, or the season
    is refused. Where the rest can't be met, the closest schedule is made, and ``schedule_report``
    says what was missed.
    """

    rounds: int | None = None
    per_round: int = 1
    off_rounds: tuple[int, ...] = ()
    interleague: str | tuple[int, ...] = "spread"
    unavailable: tuple[tuple[Any, tuple[int, ...]], ...] = ()
    fixed: tuple[tuple[int, Any, Any], ...] = ()
    rematch_gap: int | None = None
    open: bool = False
    label: str = "Round"

    def __post_init__(self) -> None:
        put = object.__setattr__
        put(self, "off_rounds", tuple(sorted(set(self.off_rounds))))
        if isinstance(self.interleague, str):
            _choice(self.interleague, INTERLEAGUE, "Calendar.interleague")
        else:
            put(self, "interleague", tuple(sorted(set(self.interleague))))
        away = self.unavailable
        items = away.items() if isinstance(away, Mapping) else away
        put(self, "unavailable", tuple((team, tuple(sorted(set(rounds)))) for team, rounds in items))
        fixed = tuple(tuple(f) for f in self.fixed)
        if any(len(f) != 3 or f[1] == f[2] for f in fixed):
            raise ValidationError("Calendar.fixed takes (round, home, away), with two different teams.")
        put(self, "fixed", fixed)
        numbers = [*self.off_rounds, *(f[0] for f in fixed), *(w for _, ws in self.unavailable for w in ws)]
        if not isinstance(self.interleague, str):
            numbers += self.interleague
        if any(w < 1 for w in numbers):
            raise ValidationError("Rounds are numbered from 1.")
        if self.per_round < 1 or (self.rounds is not None and self.rounds < 1):
            raise ValidationError("Calendar.rounds and Calendar.per_round must be at least 1.")
        if self.rematch_gap is not None and self.rematch_gap < 1:
            raise ValidationError("Calendar.rematch_gap must be at least 1.")
        if self.open and (self.rounds or numbers or self.rematch_gap or self.per_round > 1):
            raise ValidationError("An open season has no rounds, so it can't set anything about them.")

    def to_spec(self) -> dict[str, Any]:
        return {
            "rounds": self.rounds,
            "per_round": self.per_round,
            "off_rounds": list(self.off_rounds),
            "interleague": self.interleague
            if isinstance(self.interleague, str)
            else list(self.interleague),
            # Lists, not a mapping: JSON would turn the team ids into strings.
            "unavailable": [[team, list(rounds)] for team, rounds in self.unavailable],
            "fixed": [list(f) for f in self.fixed],
            "rematch_gap": self.rematch_gap,
            "open": self.open,
            "label": self.label,
        }

    def only(self, ids: set[Any]) -> Calendar:
        """The same calendar without what it says about anybody not in ``ids``."""
        return replace(
            self,
            unavailable=tuple((team, rounds) for team, rounds in self.unavailable if team in ids),
            fixed=tuple(f for f in self.fixed if ids.issuperset(f[1:])),
        )

    def for_fixtures(self) -> Calendar:
        """What still applies when the organizer supplies the schedule: its limits, not its plan."""
        return Calendar(per_round=self.per_round, label=self.label)

    @classmethod
    def from_spec(cls, spec: Mapping[str, Any]) -> Calendar:
        return _build(cls, spec)


def _build(cls: type[T], spec: Mapping[str, Any]) -> T:
    known = [f.name for f in fields(cls)]  # type: ignore[arg-type]
    unknown = set(spec) - set(known)
    if unknown:
        raise ValidationError(
            f"{cls.__name__} has no option {sorted(unknown)[0]!r}. "
            f"Its options are: {', '.join(known)}."
        )
    return cls(**{k: v for k, v in spec.items() if v is not None})
