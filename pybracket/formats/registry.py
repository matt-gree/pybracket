"""The one table of bracket formats: what each is called, what builds it, what options it takes.

Everything that builds a bracket from data rather than from a direct ``generate_*`` call comes
through here: :func:`generate`, a tournament phase's ``config``, and the rebuilds behind ``reseed``
and ``with_participants``. The options are read from each generator's own signature, so a new
generator parameter works in all of them without being listed again.
"""

from __future__ import annotations

import copy
import inspect
from collections.abc import Callable
from difflib import get_close_matches
from typing import Any

from ..advancement.engine import settle_initial
from ..errors import ReseedError, ValidationError
from ..models.audit import Audit
from ..models.bracket import Bracket
from ..models.cross_division import CrossDivision
from ..models.enums import BracketFormat, BracketState
from ..models.participant import Participant
from ..models.points import PointsSystem
from ..models.season import Calendar, Matchups
from ..series import carry_series
from ..tiebreakers.standings import deserialize_tiebreakers
from .base import Arrange
from .double_elim import generate_double_elim, seat_double_elim
from .gauntlet import generate_gauntlet
from .league import generate_league, recover_fixtures
from .round_robin import generate_round_robin
from .single_elim import generate_single_elim, seat_single_elim
from .swiss import generate_swiss

__all__ = ["generate", "build", "rebuild", "phase_config"]

_GENERATORS: dict[str, Callable[..., Bracket]] = {
    "single_elim": generate_single_elim,
    "double_elim": generate_double_elim,
    "round_robin": generate_round_robin,
    "swiss": generate_swiss,
    "gauntlet": generate_gauntlet,
    "league": generate_league,
}

# Eliminations can have their seats adjusted before the board is built (see ``Arrange``).
_SEATED: dict[str, Callable[..., Bracket]] = {
    "single_elim": seat_single_elim,
    "double_elim": seat_double_elim,
}

# What the caller of every generator supplies separately, so it is never a format option.
_NOT_OPTIONS = {"participants", "state", "audit"}

# A stored config spells these two differently from the generator argument they came from.
_CONFIG_TO_ARGUMENT = {"points_system": "points", "truncated_to": "survivors"}


def _options_of(fmt: str) -> set[str]:
    if fmt not in _GENERATORS:
        known = ", ".join(repr(f) for f in _GENERATORS)
        raise ValidationError(f"Unknown bracket format {fmt!r}: use one of {known}.")
    return set(inspect.signature(_GENERATORS[fmt]).parameters) - _NOT_OPTIONS


def _from_data(name: str, value: Any, participants: list[Participant] | None = None) -> Any:
    """An option as the generator wants it, from however JSON or a stored config carries it."""
    if name == "points" and isinstance(value, dict):
        return PointsSystem.from_spec(value)
    if name == "cross_division" and isinstance(value, dict):
        return CrossDivision.from_spec(value)
    if name == "matchups" and isinstance(value, dict):
        return Matchups.from_spec(value)
    if name == "calendar" and isinstance(value, dict):
        return Calendar.from_spec(value)
    if name == "bye_rounds":
        # JSON turns seed numbers into strings. A zero asks for nothing, so it is dropped: a
        # completed map lists every seed, and would name ones a smaller field doesn't have.
        return {int(seed): int(n) for seed, n in value.items() if int(n)} or None
    if name == "tiebreakers":
        if not value:
            return None
        return [
            tb if not isinstance(tb, dict) else deserialize_tiebreakers([tb], participants)[0]
            for tb in value
        ]
    return value


def _arguments(
    fmt: str, options: dict[str, Any], *, strict: bool, participants: list[Participant] | None = None
) -> dict[str, Any]:
    """Generator arguments from an options mapping. ``None`` means "not set"."""
    allowed = _options_of(fmt)
    out: dict[str, Any] = {}
    for key, value in options.items():
        name = _CONFIG_TO_ARGUMENT.get(key, key)
        if name not in allowed:
            if strict:
                raise ValidationError(_unknown_option(fmt, key, allowed))
            continue
        if value is not None:
            out[name] = _from_data(name, value, participants)
    return {name: value for name, value in out.items() if value is not None}


def _unknown_option(fmt: str, key: str, allowed: set[str]) -> str:
    close = get_close_matches(key, allowed, n=1)
    hint = f" Did you mean {close[0]!r}?" if close else ""
    if key == "best_of":
        hint = " Set series lengths with set_best_of() once the bracket is built."
    return f"{fmt} has no option {key!r}.{hint} Its options are: {', '.join(sorted(allowed))}."


def generate(
    format: BracketFormat | str,
    participants: list[Participant],
    *,
    state: BracketState | str = BracketState.PUBLISHED,
    audit: Audit | None = None,
    **options: Any,
) -> Bracket:
    """Generate a bracket of any format by name: ``generate("swiss", players, rounds=5)``.

    For when the format is data, such as a form a tournament organizer filled in. ``options`` are
    the keyword arguments of that format's own ``generate_*`` function, and may be JSON-shaped
    (``points={"win": 3}``, ``pairing_method="monrad"``). One the format doesn't have raises.
    """
    fmt = format.value if isinstance(format, BracketFormat) else format
    arguments = _arguments(fmt, options, strict=True, participants=participants)
    return _call(fmt, participants, state=state, audit=audit, **arguments)


def _call(fmt: str, participants: list[Participant], **arguments: Any) -> Bracket:
    if fmt == "gauntlet":
        arguments.setdefault("style", "single")  # the one option a generator insists on
    return _GENERATORS[fmt](participants, **arguments)


def build(
    fmt: str,
    participants: list[Participant],
    config: dict[str, Any],
    *,
    state: BracketState,
    arrange: Arrange | None = None,
    pool_index: int | None = None,
    divisions: int | list[list[Any]] | None = None,
) -> Bracket:
    """Build one of a tournament phase's brackets from the phase's stored ``config``.

    ``pool_index`` and ``divisions`` are the phase's to decide, and apply to the formats that have
    them. An unknown key is ignored here: ``generate_tournament`` already refused those, so one in a
    stored phase came from an older version, and mid-event is the wrong time to raise about it.
    """
    decided = {"pool_index": pool_index, "divisions": divisions}
    arguments = _arguments(fmt, {**config, **decided}, strict=False, participants=participants)
    if arrange is not None and fmt in _SEATED:
        return _SEATED[fmt](participants, state=state, arrange=arrange, **arguments)
    return _call(fmt, participants, state=state, **arguments)


def phase_config(fmt: str, config: dict[str, Any]) -> dict[str, Any]:
    """Check a phase's options, and return them the way a bracket stores its own config.

    Live objects become their specs or their stored spelling, so a tournament serializes like a
    bracket does. Raises for an option the format doesn't have.
    """
    _arguments(fmt, config, strict=True)
    out: dict[str, Any] = {}
    for key, value in config.items():
        if key == "tiebreakers" and value:
            value = [tb if isinstance(tb, dict) else tb.to_spec() for tb in value]
        elif key == "bye_rounds" and value:
            value = {int(seed): int(count) for seed, count in value.items()}
        out["points_system" if key == "points" else key] = value
    return out


# --------------------------------------------------------------------------------------
# Rebuilding a bracket from its own config
# --------------------------------------------------------------------------------------


def rebuild(bracket: Bracket, participants: list[Participant], **overrides: Any) -> Bracket:
    """The same bracket for ``participants``: every option and series length kept from its config.

    ``overrides`` replace options by generator argument name. Results are not carried, so callers
    check that nothing has been played, and carry the history (``carry_history``) themselves.
    """
    if bracket.format not in _GENERATORS:
        raise ReseedError(f"Regenerating is not supported for format {bracket.format!r}.")
    config = dict(bracket.config)
    if "bye_rounds_requested" in config:
        # What the organizer asked for, not what a field of the old size needed added to it.
        config["bye_rounds"] = config["bye_rounds_requested"]
    arguments = _arguments(bracket.format, config, strict=False, participants=participants)
    if bracket.format == "league":
        arguments.update(_league_arguments(bracket, participants))
    arguments.update(overrides)
    new = _call(bracket.format, participants, state=bracket.state, **arguments)

    ids = {p.id for p in participants}
    if awaiting := [uid for uid in bracket.config.get("awaiting", ()) if uid in ids]:
        new.config["awaiting"] = awaiting
        settle_initial(new)
    if bracket.config.get("rearranged") and "matchups" not in overrides:
        # Rebuilt from the board, but the options it started from still say who plays whom.
        ids = {p.id for p in participants}
        for name in ("double", "cross_division", "matchups", "calendar"):
            if (kept := bracket.config.get(name)) is not None:
                new.config[name] = kept.only(ids) if name in ("matchups", "calendar") else kept
        new.config["rearranged"] = True
        new.config.pop("manual_schedule", None)
    if kept_points := [row for row in bracket.config.get("adjustments", ()) if row[0] in ids]:
        new.config["adjustments"] = copy.deepcopy(kept_points)
    if "best_of" not in overrides:
        carry_series(new, bracket)
    return new


def _league_arguments(bracket: Bracket, participants: list[Participant]) -> dict[str, Any]:
    """The league options whose stored form is not simply the argument that made it."""
    config = bracket.config
    rosters: list[list[Any]] = config.get("divisions") or []
    out: dict[str, Any] = {"divisions": len(rosters) if rosters else 1}
    if config.get("explicit_divisions"):
        # The organizer chose these, so a rebuild keeps them rather than re-dealing by seed.
        # A dropped entrant leaves their division; a new one has no division to join.
        ids = {p.id for p in participants}
        listed = {pid for roster in rosters for pid in roster}
        unplaced = [p.id for p in participants if p.id not in listed]
        if unplaced:
            raise ValidationError(
                f"This league's divisions were chosen by hand, so {unplaced!r} has none. "
                f"Regenerate it with generate_league(..., divisions=[...]) naming theirs."
            )
        out["divisions"] = [[pid for pid in roster if pid in ids] for roster in rosters]
    ids = {p.id for p in participants}
    for name in ("matchups", "calendar"):
        if config.get(name) is not None:
            out[name] = config[name].only(ids)  # they may name somebody who has left
    if config.get("manual_schedule") or config.get("rearranged"):
        # Regenerating from config would silently replace a TO-supplied schedule with a generated
        # one. Nothing has been played (every caller guards that), so the board still *is* that
        # schedule: recover it and hand it back, letting the rebuild change only what it names.
        # (reseed relabels seeds, and hence a snake division assignment, not fixtures.)
        out["fixtures"] = recover_fixtures(bracket)
        out["double"] = False
        out["cross_division"] = None
        out["matchups"] = None
        if out.get("calendar") is not None:
            out["calendar"] = out["calendar"].for_fixtures()
    return out
