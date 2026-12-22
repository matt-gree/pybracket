"""How long each match's series is: setting it, and keeping it when a bracket is rebuilt."""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import Any

from .advancement.engine import draws_allowed, guard_ended
from .errors import BracketStateError, ValidationError
from .events import record
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import PLAYED_RESULTS, BracketSide, BracketState
from .models.match import Match
from .models.series import Series, apply_series, plan_after, series_for, side_of

__all__ = ["set_best_of", "carry_series"]


def set_best_of(
    bracket: Bracket,
    best_of: int | Series,
    round_overrides: dict[int, int | Series] | None = None,
    audit: Audit | None = None,
    *,
    side_overrides: dict[tuple[BracketSide | str, int], int | Series] | None = None,
) -> Bracket:
    """Set how matches are played — globally, per round, or per stage — before they start.

    Each value is a best-of number or a :class:`~pybracket.Series`, which adds a fixed-length
    series (``play_all``) and a planned label per game (``games``, e.g. the ruleset each game of
    a three-mode best-of-3 uses).

    - ``best_of``: every match not named by an override.
    - ``round_overrides``: ``{round_number: value}``, every side's round of that number.
    - ``side_overrides``: ``{(side, round_number): value}`` for one side's round, so a double
      elimination's grand final can be best-of-5 without touching winners round 1. A negative
      round counts back from that side's last round: ``(BracketSide.WINNERS, -1)`` is the winners
      final, ``(BracketSide.GRAND_FINAL, 1)`` the grand final, ``("losers", -2)`` the losers
      semifinal. Sides may be given by value (``"winners"``) for callers working from JSON.

    The most specific wins: side override, then round override, then ``best_of``. The setting is
    kept in the bracket's config, so Swiss rounds paired later are played the same way.

    Refused for any match whose series would change after it has begun (a result or a game is
    in). An even length can end level, which is a match draw. Where draws are not enabled it needs
    ``play_all``, and a level series then goes to one deciding game.
    """
    guard_ended(bracket)
    default = Series.coerce(best_of)
    rounds = {int(n): Series.coerce(v) for n, v in (round_overrides or {}).items()}
    sides = {
        (side, number): Series.coerce(v)
        for (side, number), v in (
            (_resolve_stage(bracket, key), value) for key, value in (side_overrides or {}).items()
        )
    }
    for series in [default, *rounds.values(), *sides.values()]:
        _validate_series(bracket, series)

    def assigned(m: Match) -> Series:
        return sides.get((m.bracket_side, m.round_number)) or rounds.get(m.round_number) or default

    if bracket.state is not BracketState.DRAFT:
        changed = [
            m.id
            for m in bracket.matches
            if (m.advancement_type in PLAYED_RESULTS or m.games)
            and _series_of(m) != _as_played(assigned(m), m)
        ]
        if changed:
            raise BracketStateError(
                f"Matches {changed} have already begun; their series cannot change. Override "
                f"only rounds that have not started."
            )

    b = copy.deepcopy(bracket)
    spec: dict[str, Any] = {
        "default": default.to_spec(),
        "rounds": [[n, s.to_spec()] for n, s in sorted(rounds.items())],
        "sides": [[side.value, n, s.to_spec()] for (side, n), s in sides.items()],
    }
    from_end = [
        [side_of(side).value, number, _resolve_stage(bracket, (side, number))[1]]
        for side, number in side_overrides or {}
        if number < 0
    ]
    if from_end:
        # "The last round", which is a different number if the field changes size: see carry_series.
        spec["from_end"] = from_end
    b.config["series"] = spec
    _apply_stored(b)
    data: dict[str, Any] = {"best_of": default.best_of}
    if rounds or sides or default != Series(default.best_of):
        data["series"] = b.config["series"]
    record(b, "set_best_of", data=data, audit=audit)
    return b


def _series_of(m: Match) -> Series:
    return Series(best_of=m.best_of, play_all=m.play_all, games=tuple(m.game_plan))


def _as_played(series: Series, m: Match) -> Series:
    """``series`` with its modes in the order this match has been playing them."""
    return replace(series, games=tuple(plan_after(series.games, m.game_plan[: len(m.games)])))


def _validate_series(bracket: Bracket, series: Series) -> None:
    if series.best_of < 1:
        raise ValidationError("best_of must be a positive integer.")
    if series.best_of % 2 == 0 and not series.play_all and not draws_allowed(bracket):
        raise ValidationError(
            "An even best_of is only allowed when draws are enabled (a level series draws), or "
            "with Series(n, play_all=True), where a level series goes to one deciding game."
        )
    if len(series.games) > series.best_of:
        raise ValidationError(
            f"{len(series.games)} planned games do not fit a best-of-{series.best_of}."
        )


def _resolve_stage(bracket: Bracket, key: tuple[BracketSide | str, int]) -> tuple[BracketSide, int]:
    """Turn ``(side, round)`` into a concrete round, counting a negative round from the end."""
    try:
        side_value, number = key
        side = side_of(side_value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            f"side_overrides keys are (side, round_number) pairs, got {key!r}."
        ) from exc
    numbers = _round_numbers(bracket, side)
    if not numbers:
        raise ValidationError(f"This bracket has no {side.value} rounds.")
    resolved = max(numbers) + 1 + number if number < 0 else number
    if resolved not in numbers:
        raise ValidationError(
            f"No {side.value} round {number} (this bracket has {side.value} rounds "
            f"{min(numbers)} to {max(numbers)})."
        )
    return side, resolved


def _round_numbers(bracket: Bracket, side: BracketSide) -> set[int]:
    """Every round of a side, counting Swiss rounds that are not paired yet."""
    numbers = {m.round_number for m in bracket.matches if m.bracket_side is side}
    if bracket.format == "swiss" and side is BracketSide.WINNERS:
        numbers |= set(range(1, int(bracket.config.get("rounds", 0)) + 1))
    return numbers


def _apply_stored(b: Bracket) -> None:
    """Write ``config["series"]`` onto every match, and onto each round it names (in place)."""
    spec = b.config["series"]
    for m in b.matches:
        series = series_for(b.config, m)
        assert series is not None  # a stored spec always has a default
        apply_series(m, series)
    named = {int(n): Series.from_spec(s).best_of for n, s in spec["rounds"]}
    staged = {(side_of(side), int(n)): Series.from_spec(s).best_of for side, n, s in spec["sides"]}
    for r in b.rounds:
        r.best_of = staged.get((r.bracket_side, r.number), named.get(r.number, r.best_of))


def carry_series(new: Bracket, old: Bracket) -> None:
    """Give ``new``, rebuilt from ``old``, the series lengths that were set on it (in place).

    An override counted from the end ("the winners final") follows the end of the new bracket. One
    for a round the new bracket doesn't have is dropped.
    """
    if "series" not in old.config:
        return
    spec = copy.deepcopy(old.config["series"])
    ends = {(side, int(was)): int(number) for side, number, was in spec.pop("from_end", [])}
    sides, from_end = [], []
    for side, n, series in spec["sides"]:
        numbers = _round_numbers(new, side_of(side))
        back = ends.get((side, int(n)))
        if back is not None:
            n = max(numbers, default=0) + 1 + back
        if n not in numbers:
            continue
        sides.append([side, n, series])
        if back is not None:
            from_end.append([side, back, n])
    spec["sides"] = sides
    if from_end:
        spec["from_end"] = from_end
    new.config["series"] = spec
    _apply_stored(new)
