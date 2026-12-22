"""Changing who is in a bracket: opening it for play, reseeding, joining, dropping, renaming."""

from __future__ import annotations

import copy
from typing import Any

from .advancement.engine import guard_ended, open_for_play, settle_initial
from .errors import (
    BracketStateError,
    ParticipantNotFoundError,
    ReseedError,
    ValidationError,
)
from .events import carry_history, record
from .formats.base import make_match
from .formats.late_entry import schedule_late_entrant
from .formats.league_transforms import reject_manual
from .formats.registry import rebuild
from .models.audit import Audit
from .models.bracket import Bracket
from .models.enums import (
    PLAYED_RESULTS,
    STANDINGS_FORMATS,
    BracketSide,
    BracketState,
    ByeCredit,
)
from .models.participant import Participant
from .utils.validation import validate_participants

__all__ = [
    "add_participant",
    "publish_bracket",
    "rename_participant",
    "reseed",
    "with_participants",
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
    open_for_play(b)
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
    guard_ended(bracket)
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
    return rebuild(bracket, reseeded)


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
    guard_ended(bracket)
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
    reject_manual(bracket, "with_participants")

    old_ids = {p.id for p in bracket.participants}
    field = copy.deepcopy(participants)
    new_ids = {p.id for p in field}

    b = rebuild(bracket, field)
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
    bye_credit: ByeCredit | str | None = None,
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
    if bye_credit is not None:
        bye_credit = ByeCredit.coerce(bye_credit)
    fmt = bracket.format
    if fmt not in STANDINGS_FORMATS:
        raise BracketStateError(
            "Late entry needs a Swiss, round robin or league bracket: an elimination "
            "bracket's slots are fixed once play starts. Reshape the field with "
            "with_participants() before play."
        )
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError(
            "This bracket is still DRAFT; grow the field with with_participants() instead."
        )
    guard_ended(bracket)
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
