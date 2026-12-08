from __future__ import annotations

import copy
from typing import Any

from .advancement.engine import (
    PLAYED_RESULTS,
    _apply_format_hooks,
    _draws_allowed,
    settle_initial,
)
from .errors import (
    BracketStateError,
    ParticipantNotFoundError,
    ReseedError,
    ValidationError,
)
from .events import carry_history, record
from .models.audit import Audit
from .models.bracket import Bracket
from .models.cross_division import CrossDivision
from .models.enums import BracketSide, BracketState, ByeCredit, PairingMethod
from .models.match import Match
from .models.participant import Participant
from .models.points import PointsSystem
from .models.series import Series, apply_series, side_of
from .utils.validation import validate_participants

__all__ = [
    "add_participant",
    "publish_bracket",
    "rename_participant",
    "reseed",
    "set_best_of",
    "with_participants",
    "with_home_away",
    "with_best_of",
    "with_points",
    "with_cross_division",
]


def publish_bracket(bracket: Bracket, audit: Audit | None = None) -> Bracket:
    """Transition a standalone DRAFT bracket to PUBLISHED, locking it in for play.

    Re-settles the bracket — resolving construction-time byes and initial statuses and
    re-establishing any format-specific frontier (e.g. a gauntlet's opponent-choice round) —
    so play can begin immediately. Use this for a standalone bracket generated in DRAFT; a
    bracket inside a :class:`Tournament` is published via ``publish_phase`` instead.
    """
    if bracket.state is not BracketState.DRAFT:
        raise BracketStateError("Bracket must be in DRAFT state to publish.")
    b = copy.deepcopy(bracket)
    b.state = BracketState.PUBLISHED
    settle_initial(b)
    # Re-establish any format-specific frontier (e.g. a gauntlet's opponent-choice round) that
    # settle_initial does not set up, mirroring generate_* and report_result.
    _apply_format_hooks(b)
    record(b, "publish_bracket", audit=audit)
    return b


def _has_played(bracket: Bracket) -> bool:
    return any(m.advancement_type in PLAYED_RESULTS for m in bracket.matches)


def reseed(
    bracket: Bracket, new_seed_order: list[Any], audit: Audit | None = None
) -> Bracket:
    """Reorder seeds and regenerate. Valid only before any match has been played."""
    b = _reseed_rebuild(bracket, new_seed_order)
    # Regenerated, not copied — so it starts with a fresh history unless we carry the old one.
    carry_history(b, bracket)
    record(b, "reseed", data={"new_seed_order": list(new_seed_order)}, audit=audit)
    return b


def _reseed_rebuild(bracket: Bracket, new_seed_order: list[Any]) -> Bracket:
    if bracket.state is not BracketState.DRAFT and _has_played(bracket):
        raise BracketStateError(
            "Cannot reseed a published bracket once matches have been played."
        )

    by_id = {p.id: p for p in bracket.participants}
    if set(new_seed_order) != set(by_id):
        raise ReseedError("new_seed_order must be a permutation of the existing participants.")

    reseeded = [
        Participant(
            id=pid,
            seed=i + 1,
            name=by_id[pid].name,
            stats=dict(by_id[pid].stats),
            withdrawn=by_id[pid].withdrawn,
        )
        for i, pid in enumerate(new_seed_order)
    ]
    return _regenerate(bracket, reseeded)


def _regenerate(bracket: Bracket, participants: list[Participant]) -> Bracket:
    """Rebuild ``bracket`` from its own config with a different participant list.

    Keeps the original ``state``: the single/double-elim generators are born ``PUBLISHED``
    (no ``state=`` parameter), so it is stamped back afterwards — a DRAFT bracket being
    reshaped while signups are open must stay DRAFT.
    """
    from .tiebreakers.standings import deserialize_tiebreakers

    cfg = bracket.config
    fmt = bracket.format
    survivors = cfg.get("truncated_to")

    if fmt == "single_elim":
        from .formats.single_elim import generate_single_elim

        bye_rounds = cfg.get("bye_rounds")
        new = generate_single_elim(
            participants,
            third_place_match=bool(cfg.get("third_place_match", False)),
            protected_seeds=0 if bye_rounds else int(cfg.get("protected_seeds", 0)),
            bye_rounds={int(k): int(v) for k, v in bye_rounds.items()} if bye_rounds else None,
            survivors=int(survivors) if survivors is not None else None,
        )
        new.state = bracket.state
        return new
    if fmt == "double_elim":
        from .formats.double_elim import generate_double_elim

        new = generate_double_elim(
            participants,
            grand_final_reset=bool(cfg.get("grand_final_reset", True)),
            protected_seeds=int(cfg.get("protected_seeds", 0)),
            survivors=int(survivors) if survivors is not None else None,
        )
        new.state = bracket.state
        return new
    if fmt == "round_robin":
        from .formats.round_robin import generate_round_robin

        pool_index = cfg.get("pool_index")
        return generate_round_robin(
            participants,
            tiebreakers=deserialize_tiebreakers(cfg.get("tiebreakers"), participants),
            points=PointsSystem.coerce(cfg.get("points_system")),
            times=int(cfg.get("times", 1)),
            state=bracket.state,
            pool_index=int(pool_index) if pool_index is not None else None,
        )
    if fmt == "league":
        from .formats.league import generate_league

        params = _league_params(bracket, participants)
        return generate_league(participants, state=bracket.state, **params)
    if fmt == "swiss":
        from .formats.swiss import generate_swiss

        method = cfg.get("pairing_method", PairingMethod.DUTCH)
        if isinstance(method, str):
            method = PairingMethod(method)
        return generate_swiss(
            participants,
            rounds=int(cfg["rounds"]) if "rounds" in cfg else None,
            pairing_method=method,
            tiebreakers=deserialize_tiebreakers(cfg.get("tiebreakers"), participants),
            allow_bye=bool(cfg.get("allow_bye", True)),
            points=PointsSystem.coerce(cfg.get("points_system")),
            accelerated_rounds=int(cfg.get("accelerated_rounds", 0)),
            state=bracket.state,
        )
    if fmt == "gauntlet":
        from .formats.gauntlet import generate_gauntlet

        return generate_gauntlet(
            participants,
            style=cfg.get("style", "single"),
            opponent_choice=bool(cfg.get("opponent_choice", False)),
            choice_scope=cfg.get("choice_scope", "round"),
            state=bracket.state,
        )
    raise ReseedError(f"Regenerating is not supported for format {fmt!r}.")


def with_participants(
    bracket: Bracket, participants: list[Participant], audit: Audit | None = None
) -> Bracket:
    """Regenerate with a different field — entrants added or dropped before play begins.

    The signup-window ergonomic: keep the bracket in DRAFT while the field firms up, call this
    as entrants arrive or scratch, and the bracket reshapes itself without losing its history.
    Valid until the first result is reported, like :func:`reseed`. The new list is taken as a
    ``generate_*`` call would take it — seeds as given (gaps left by a dropped entrant are fine),
    every format option kept from the bracket's config.

    A manual-fixtures league is refused: its schedule names participant ids the library did not
    choose and cannot rewrite — regenerate it with ``generate_league(..., fixtures=...)``.
    """
    if bracket.state is not BracketState.DRAFT and _has_played(bracket):
        hint = (
            " For a started Swiss event, late entry is add_participant()."
            if bracket.format == "swiss"
            else ""
        )
        raise BracketStateError(
            "Cannot change the field of a published bracket once matches have been played."
            + hint
        )
    _reject_manual(bracket, "with_participants")

    old_ids = {p.id for p in bracket.participants}
    field = copy.deepcopy(participants)
    new_ids = {p.id for p in field}

    b = _regenerate(bracket, field)
    carry_history(b, bracket)
    record(
        b,
        "with_participants",
        data={
            "added": [p.id for p in field if p.id not in old_ids],
            "removed": [p.id for p in bracket.participants if p.id not in new_ids],
        },
        audit=audit,
    )
    return b


def add_participant(
    bracket: Bracket,
    participant: Participant,
    bye_credit: ByeCredit | None = None,
    audit: Audit | None = None,
    *,
    division: int | None = None,
) -> Bracket:
    """Enter a participant into an event that has already started.

    **Swiss** (FIDE-style late entry): later rounds are paired lazily from standings, so the
    entrant simply joins the field the next ``advance_swiss_round`` pairs. By default the rounds
    they missed score zero — the FIDE default for late entries — so they start from the bottom
    score group; the standings engine needs no new input, a smaller record is simply a smaller
    record. ``bye_credit`` awards a bye *for each round they missed* instead: ``ByeCredit.DRAW``
    is the common TO courtesy (a half-point per missed round, lichess style), ``WIN`` full
    credit, ``ZERO`` an on-the-board record of the absence with no score. The credit lives on
    real bye matches in those rounds, so standings keep re-deriving from the board — and, per
    FIDE, a player holding any bye is passed over for the pairing-allocated bye later.

    **Round robin and league**: the entrant gets a fixture against everyone they would have met
    (every active participant in a round robin, ``times`` over; their division in a league, both
    legs in a double league, plus every other division when cross-division play is a full round
    robin). The games go into open slots in rounds nobody has played yet, then into rounds
    appended at the end; nothing already scheduled moves (see ``formats/late_entry.py``).
    ``division`` picks a league division by index; by default the smallest. Missed games do not
    exist here — every game is still to be played — so ``bye_credit`` is refused.

    Elimination formats cannot absorb a newcomer once play starts: reshape those fields with
    :func:`with_participants` while nothing has been played. That is also the right tool for any
    format whose first round has no results yet: it rebuilds the schedule with the newcomer in it
    rather than bolting their games on.
    """
    fmt = bracket.format
    if fmt not in ("swiss", "round_robin", "league"):
        raise BracketStateError(
            "Late entry needs a Swiss, round robin or league bracket: an elimination "
            "bracket's slots are fixed once play starts. Reshape the field with "
            "with_participants() before play."
        )
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError(
            "This bracket is still DRAFT; grow the field with with_participants() instead."
        )
    existing = next((p for p in bracket.participants if p.id == participant.id), None)
    if existing is not None:
        if existing.withdrawn:
            raise ValidationError(
                f"Participant {participant.id!r} is already in this bracket, withdrawn. "
                "reinstate() brings them back; substitute() re-points their remaining "
                "schedule to someone else."
            )
        raise ValidationError(f"Participant {participant.id!r} is already in this bracket.")
    if participant.withdrawn:
        raise ValidationError("A late entrant must join active, not withdrawn.")
    merged = [*bracket.participants, participant]
    validate_participants(merged)

    if fmt != "swiss":
        if bye_credit is not None:
            raise ValidationError(
                "bye_credit is for Swiss: a round robin or league entrant misses no games, "
                "they are all scheduled."
            )
        if fmt == "league" and bracket.config.get("manual_schedule"):
            raise ValidationError(
                "This league's schedule was supplied by hand. Add the entrant's games with "
                "with_fixtures() instead, so they land where you want them."
            )
        b = copy.deepcopy(bracket)
        b.participants.append(copy.deepcopy(participant))
        from .formats.late_entry import schedule_late_entrant

        new_ids, joined = schedule_late_entrant(b, b.participants[-1], division)
        settle_initial(b)
        data: dict[str, Any] = {"matches": new_ids}
        if joined is not None:
            data["division"] = joined
        record(b, "add_participant", target=participant.id, data=data, audit=audit)
        return b

    if division is not None:
        raise ValidationError("division= applies to a league.")
    current_round = max((m.round_number for m in bracket.matches), default=0)
    if current_round >= int(bracket.config["rounds"]):
        raise BracketStateError(
            "The final Swiss round is already paired; there is no future round to enter."
        )

    b = copy.deepcopy(bracket)
    b.participants.append(copy.deepcopy(participant))
    data = {"joined_after_round": current_round}
    if bye_credit is not None:
        from .formats.base import make_match

        next_id = max(m.id for m in b.matches) + 1
        credited: list[int] = []
        for r in sorted(b.rounds, key=lambda r: r.number):
            m = make_match(next_id, r.number, BracketSide.WINNERS, participant.id, None)
            m.bye_credit = bye_credit
            b.matches.append(m)
            r.match_ids.append(m.id)
            credited.append(r.number)
            next_id += 1
        settle_initial(b)
        data["bye_credit"] = bye_credit.value
        data["credited_rounds"] = credited
    record(b, "add_participant", target=participant.id, data=data, audit=audit)
    return b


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
    in). An even length (a series that can end level) is allowed only where draws are enabled,
    since a level series settles as a match draw.
    """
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
            and _series_of(m) != assigned(m)
        ]
        if changed:
            raise BracketStateError(
                f"Matches {changed} have already begun; their series cannot change. Override "
                f"only rounds that have not started."
            )

    b = copy.deepcopy(bracket)
    for m in b.matches:
        apply_series(m, assigned(m))
    for r in b.rounds:
        override = sides.get((r.bracket_side, r.number)) or rounds.get(r.number)
        if override is not None:
            r.best_of = override.best_of
    b.config["series"] = {
        "default": default.to_spec(),
        "rounds": [[n, s.to_spec()] for n, s in sorted(rounds.items())],
        "sides": [[side.value, n, s.to_spec()] for (side, n), s in sides.items()],
    }
    data: dict[str, Any] = {"best_of": default.best_of}
    if rounds or sides or default != Series(default.best_of):
        data["series"] = b.config["series"]
    record(b, "set_best_of", data=data, audit=audit)
    return b


def _series_of(m: Match) -> Series:
    return Series(best_of=m.best_of, play_all=m.play_all, games=tuple(m.game_plan))


def _validate_series(bracket: Bracket, series: Series) -> None:
    if series.best_of < 1:
        raise ValidationError("best_of must be a positive integer.")
    if series.best_of % 2 == 0 and not _draws_allowed(bracket):
        raise ValidationError(
            "An even best_of is only allowed when draws are enabled (a level series draws)."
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
    numbers = {m.round_number for m in bracket.matches if m.bracket_side is side}
    if bracket.format == "swiss" and side is BracketSide.WINNERS:
        numbers |= set(range(1, int(bracket.config.get("rounds", 0)) + 1))
    if not numbers:
        raise ValidationError(f"This bracket has no {side.value} rounds.")
    resolved = max(numbers) + 1 + number if number < 0 else number
    if resolved not in numbers:
        raise ValidationError(
            f"No {side.value} round {number} (this bracket has {side.value} rounds "
            f"{min(numbers)} to {max(numbers)})."
        )
    return side, resolved


def rename_participant(
    bracket: Bracket,
    participant_id: Any,
    name: str,
    *,
    audit: Audit | None = None,
) -> Bracket:
    """Relabel an entry mid-competition, record intact — the continuity half of substitution.

    A participant id names an *entry* in the competition, not a person; the library never knew
    who was playing. When the rulebook says the record belongs to the slot — a new player takes
    over an entry at the tail end of a league and inherits its run at the standings — nothing on
    the board changes: the entry keeps playing its remaining matches under the same id, record
    intact. This op adds the bookkeeping that makes that a real handoff: the display name follows
    the new player, and one audited event lands in the history (put who came in and why in
    ``Audit.note``). When records are personal rather than the slot's, use
    :func:`~pybracket.substitute` instead — that one splits the record at the handoff and shows
    both identities.
    """
    if not name:
        raise ValidationError("Participant name cannot be empty.")
    if not any(p.id == participant_id for p in bracket.participants):
        raise ParticipantNotFoundError(
            f"Participant {participant_id!r} is not in this bracket.",
            participant_id=participant_id,
        )
    b = copy.deepcopy(bracket)
    p = next(x for x in b.participants if x.id == participant_id)
    old = p.name
    p.name = name
    record(
        b,
        "rename_participant",
        target=participant_id,
        data={"from": old, "to": name},
        audit=audit,
    )
    return b


# --------------------------------------------------------------------------------------
# League transforms — composable sugar that rebuild the schedule with a new option.
# Each operates before play starts (DRAFT, or PUBLISHED with no results) and otherwise raises,
# mirroring reseed's state rules. A league is fully determined by its config + participants, so a
# transform is a regenerate with one option overridden — which keeps them composable.
# --------------------------------------------------------------------------------------


def _rebuild_league(bracket: Bracket, **overrides: Any) -> Bracket:
    if bracket.format != "league":
        raise ValidationError("League transforms apply only to a league bracket.")
    if _has_played(bracket):
        raise BracketStateError("Cannot transform a league once results have been reported.")

    from .formats.league import generate_league

    params = _league_params(bracket, bracket.participants)
    params.update(overrides)
    new = generate_league(bracket.participants, state=bracket.state, **params)
    # A transform *regenerates*: `new` is a fresh bracket with a fresh history, so without this
    # every transform would silently erase everything that came before it.
    carry_history(new, bracket)
    return new


def _league_params(bracket: Bracket, participants: list[Participant]) -> dict[str, Any]:
    """The ``generate_league`` arguments that rebuild this league for ``participants``.

    One place for every regenerate path (``reseed``, ``with_participants``, the ``with_*``
    transforms), so an option added to leagues cannot be kept by one path and dropped by another.
    """
    from .tiebreakers.standings import deserialize_tiebreakers

    cfg = bracket.config
    rosters: list[list[Any]] = cfg.get("divisions") or []
    divisions: int | list[list[Any]] = len(rosters) if rosters else 1
    if cfg.get("explicit_divisions"):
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
        divisions = [[pid for pid in roster if pid in ids] for roster in rosters]
    tb_specs = cfg.get("tiebreakers")
    params: dict[str, Any] = {
        "divisions": divisions,
        "double": bool(cfg.get("double", False)),
        "best_of": int(cfg.get("best_of", 1)),
        "points": PointsSystem.coerce(cfg.get("points_system")),
        "cross_division": cfg.get("cross_division"),
        "tiebreakers": deserialize_tiebreakers(tb_specs, participants) if tb_specs else None,
        "intra_division": bool(cfg.get("intra_division", True)),
    }
    if cfg.get("manual_schedule"):
        # Regenerating from config would silently replace a TO-supplied schedule with a generated
        # one. Nothing has been played (every caller guards that), so the board still *is* that
        # schedule: recover it and hand it back, letting the rebuild change only what it names.
        # (reseed relabels seeds, and hence a snake division assignment, not fixtures.)
        params["fixtures"] = _recover_fixtures(bracket)
        params["double"] = False
        params["cross_division"] = None
    return params


def _reject_manual(bracket: Bracket, transform: str) -> None:
    """Transforms that *generate* fixtures have nothing to say about a TO-supplied schedule."""
    if bracket.format == "league" and bracket.config.get("manual_schedule"):
        raise ValidationError(
            f"{transform}() generates a schedule, which this league supplies itself. "
            f"Regenerate it with generate_league(..., fixtures=...) instead."
        )


def _recover_fixtures(bracket: Bracket) -> list[list[tuple[Any, Any]]]:
    """Read a manual league's schedule back off its matches, as generate_league's fixtures shape."""
    by_week: dict[int, list[tuple[Any, Any]]] = {}
    for m in bracket.matches:
        week = int(m.metadata.get("matchweek", m.round_number))
        by_week.setdefault(week, []).append((m.participant1_id, m.participant2_id))
    return [by_week[week] for week in sorted(by_week)]


def with_home_away(league: Bracket, audit: Audit | None = None) -> Bracket:
    """Rebuild a league as a home/away double round-robin (before any results)."""
    _reject_manual(league, "with_home_away")
    b = _rebuild_league(league, double=True)
    record(b, "with_home_away", audit=audit)
    return b


def with_best_of(league: Bracket, best_of: int, audit: Audit | None = None) -> Bracket:
    """Rebuild a league with a new best-of for every match (before any results)."""
    b = _rebuild_league(league, best_of=best_of)
    record(b, "with_best_of", data={"best_of": best_of}, audit=audit)
    return b


def with_points(
    league: Bracket, points: PointsSystem, audit: Audit | None = None
) -> Bracket:
    """Rebuild a league with a points system — W/D/L points and draws (before any results)."""
    b = _rebuild_league(league, points=points)
    record(b, "with_points", audit=audit)
    return b


def with_cross_division(
    league: Bracket, cross_division: CrossDivision, audit: Audit | None = None
) -> Bracket:
    """Rebuild a league with inter-division play layered on (before any results)."""
    _reject_manual(league, "with_cross_division")
    b = _rebuild_league(league, cross_division=cross_division)
    record(b, "with_cross_division", audit=audit)
    return b
