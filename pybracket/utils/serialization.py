from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

from ..errors import ValidationError
from ..models.audit import Audit, Event
from ..models.bracket import Bracket
from ..models.cross_division import CrossDivision
from ..models.enums import (
    AdvancementType,
    BracketSide,
    BracketState,
    ByeCredit,
    MatchStatus,
    PairingMethod,
)
from ..models.game import Game
from ..models.match import Match
from ..models.participant import Participant
from ..models.points import PointsSystem
from ..models.round import Round
from ..models.season import Calendar, Matchups
from ..models.series import _as_json, as_label
from ..models.tournament import Phase, Qualification, SlotRef, Tournament

__all__ = [
    "SCHEMA_VERSION",
    "bracket_to_dict",
    "bracket_from_dict",
    "bracket_to_json",
    "bracket_from_json",
    "tournament_to_dict",
    "tournament_from_dict",
    "tournament_to_json",
    "tournament_from_json",
    "event_to_dict",
    "event_from_dict",
]

SCHEMA_VERSION = 1
"""Version of the serialized dict/JSON shape, stamped as ``schema_version`` on every payload.

The caller owns persistence, so they inherit every change to this shape; the stamp is what lets
them tell stored payloads apart. Bump it whenever a change would make an older payload load
wrong (a renamed/removed key, or a changed meaning) — not for a purely additive key that older
readers can ignore and newer readers can default.
"""


MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}
"""Upgrades a stored payload from version ``v`` to ``v + 1``, keyed by ``v``.

Every ``SCHEMA_VERSION`` bump adds one entry, and a golden payload of the old version under
``tests/fixtures/`` proves it. A step receives the whole payload (a tournament's includes its
phase brackets) and returns the upgraded one with ``schema_version`` set to ``v + 1``.
"""


def _upgrade(data: dict[str, Any]) -> dict[str, Any]:
    """Bring a payload up to ``SCHEMA_VERSION``, or reject one this version cannot read.

    An absent stamp predates versioning (== v1): it must never be read as the current version,
    or the first bump would load every pre-versioning payload under the new shape.
    """
    version = data.get("schema_version", 1)
    if not isinstance(version, int) or version < 1 or version > SCHEMA_VERSION:
        raise ValidationError(
            f"Unsupported schema_version {version!r}: this pybracket reads 1 to "
            f"{SCHEMA_VERSION}. A newer payload was written by a newer version."
        )
    while version < SCHEMA_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise ValidationError(f"No migration from schema_version {version} to {version + 1}.")
        data = step(data)
        version += 1
    return data


def _audit_to_dict(a: Audit) -> dict[str, Any]:
    return {"by": a.by, "at": a.at, "note": dict(a.note)}


def _audit_from_dict(d: dict[str, Any]) -> Audit:
    return Audit(by=d.get("by"), at=d.get("at"), note=dict(d.get("note", {})))


def event_to_dict(e: Event) -> dict[str, Any]:
    """One history entry as a plain dict: the shape of a row in a caller's event table."""
    return _event_to_dict(e)


def event_from_dict(d: dict[str, Any]) -> Event:
    """The inverse of :func:`event_to_dict`."""
    return _event_from_dict(d)


def _event_to_dict(e: Event) -> dict[str, Any]:
    return {
        "seq": e.seq,
        "op": e.op,
        "target": e.target,
        "data": dict(e.data),
        "audit": _audit_to_dict(e.audit),
    }


def _event_from_dict(d: dict[str, Any]) -> Event:
    return Event(
        seq=int(d["seq"]),
        op=d["op"],
        target=d.get("target"),
        data=dict(d.get("data", {})),
        audit=_audit_from_dict(d.get("audit", {})),
    )


def _participant_to_dict(p: Participant) -> dict[str, Any]:
    return {
        "id": p.id,
        "seed": p.seed,
        "name": p.name,
        "stats": dict(p.stats),
        "withdrawn": p.withdrawn,
    }


def _participant_from_dict(d: dict[str, Any]) -> Participant:
    return Participant(
        id=d["id"],
        seed=d["seed"],
        name=d["name"],
        stats=dict(d.get("stats", {})),
        withdrawn=bool(d.get("withdrawn", False)),
    )


def _stats_to_dict(stats: dict[str, dict[Any, float]]) -> dict[str, dict[Any, float]]:
    # Inner keys are participant ids, and JSON object keys must be strings — json.dumps'
    # `default=` hook never sees dict *keys*, so a UUID id that serializes fine as a slot value
    # would crash here. Stringify on write; `_coerce_bracket_stat_ids` maps the keys back to the
    # typed participant ids on load (which is already how int keys survive the JSON round-trip).
    if not stats:
        return {}
    return {name: {str(pid): v for pid, v in vals.items()} for name, vals in stats.items()}


def _stats_from_dict(stats: dict[str, Any]) -> dict[str, dict[Any, float]]:
    if not stats:
        return {}
    # Per-id stat contributions, keyed by stat name then participant id. JSON stringifies the
    # inner id keys; the keys are mapped back to their typed participant ids by
    # `_coerce_bracket_stat_ids` once the participant list is known.
    return {name: {pid: _number(v) for pid, v in vals.items()} for name, vals in stats.items()}


def _number(v: Any) -> float:
    """A stat value as stored: an int stays an int, so a payload re-saves to the same JSON.

    JSON already keeps 3 and 3.0 apart, so coercing every value to float only made a reloaded
    bracket serialize differently from the one that was saved (3 became 3.0).
    """
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return float(v)


def _coerce_stat_ids(stats: dict[str, dict[Any, float]], id_by_str: dict[str, Any]) -> None:
    for name, vals in list(stats.items()):
        stats[name] = {id_by_str.get(str(k), k): v for k, v in vals.items()}


def _coerce_bracket_stat_ids(bracket: Bracket) -> None:
    """Map stringified stat-dict keys back to their typed participant ids (after JSON keys it).

    JSON object keys are always strings, so a stat dict keyed by an int (or UUID) participant id
    comes back stringified. Once the bracket's participants are known, restore each stat key to
    the matching participant id type so accumulation can look stats up by id.
    """
    id_by_str = {str(p.id): p.id for p in bracket.participants}
    if not id_by_str:
        return
    for m in bracket.matches:
        if m.stats:
            _coerce_stat_ids(m.stats, id_by_str)
        for g in m.games:
            _coerce_stat_ids(g.stats, id_by_str)


def _game_to_dict(g: Game) -> dict[str, Any]:
    out: dict[str, Any] = {
        "number": g.number,
        "winner_id": g.winner_id,
        "loser_id": g.loser_id,
        "stats": _stats_to_dict(g.stats),
        "metadata": dict(g.metadata),
    }
    if g.decided_in is not None:
        out["decided_in"] = g.decided_in
    return out


def _game_from_dict(d: dict[str, Any]) -> Game:
    return Game(
        number=d["number"],
        winner_id=d.get("winner_id"),
        loser_id=d.get("loser_id"),
        stats=_stats_from_dict(d.get("stats", {})),
        metadata=dict(d.get("metadata", {})),
        decided_in=d.get("decided_in"),
    )


# Calling an enum on a value, or reading ``.value``, runs Python code, three times per match. These
# tables and ``_value_`` (the plain attribute behind ``.value``) avoid it. An unknown value still reaches the enum, which raises.
_SIDES = {e.value: e for e in BracketSide}
_STATUSES = {e.value: e for e in MatchStatus}
_ADVANCEMENTS = {e.value: e for e in AdvancementType}


def _match_to_dict(m: Match) -> dict[str, Any]:
    out = {
        "id": m.id,
        "round_number": m.round_number,
        "bracket_side": m.bracket_side._value_,
        "participant1_id": m.participant1_id,
        "participant2_id": m.participant2_id,
        "winner_id": m.winner_id,
        "loser_id": m.loser_id,
        "advancement_type": m.advancement_type._value_ if m.advancement_type else None,
        "next_winner_match_id": m.next_winner_match_id,
        "next_loser_match_id": m.next_loser_match_id,
        "status": m.status._value_,
        "best_of": m.best_of,
        "metadata": dict(m.metadata),
        "games": [_game_to_dict(g) for g in m.games] if m.games else [],
        "stats": _stats_to_dict(m.stats),
    }
    if m.bye_credit is not None:
        out["bye_credit"] = m.bye_credit.value
    if m.decided_in is not None:
        out["decided_in"] = m.decided_in
    if m.play_all:
        out["play_all"] = True
    if m.game_plan:
        out["game_plan"] = [_as_json(g) for g in m.game_plan]
    return out


def _match_from_dict(d: dict[str, Any]) -> Match:
    adv = d.get("advancement_type")
    credit = d.get("bye_credit")
    return Match(
        bye_credit=ByeCredit(credit) if credit else None,
        id=d["id"],
        round_number=d["round_number"],
        bracket_side=_SIDES.get(d["bracket_side"]) or BracketSide(d["bracket_side"]),
        participant1_id=d["participant1_id"],
        participant2_id=d["participant2_id"],
        winner_id=d["winner_id"],
        loser_id=d["loser_id"],
        advancement_type=(_ADVANCEMENTS.get(adv) or AdvancementType(adv)) if adv else None,
        next_winner_match_id=d["next_winner_match_id"],
        next_loser_match_id=d["next_loser_match_id"],
        status=_STATUSES.get(d["status"]) or MatchStatus(d["status"]),
        best_of=d.get("best_of", 1),
        metadata=dict(d.get("metadata", {})),
        games=[_game_from_dict(g) for g in d.get("games", [])],
        stats=_stats_from_dict(d.get("stats", {})),
        decided_in=d.get("decided_in"),
        play_all=bool(d.get("play_all", False)),
        game_plan=[as_label(g) for g in d.get("game_plan", [])],
    )


def _round_to_dict(r: Round) -> dict[str, Any]:
    return {
        "number": r.number,
        "bracket_side": r.bracket_side.value,
        "match_ids": list(r.match_ids),
        "name": r.name,
        "best_of": r.best_of,
    }


def _round_from_dict(d: dict[str, Any]) -> Round:
    return Round(
        number=d["number"],
        bracket_side=BracketSide(d["bracket_side"]),
        match_ids=list(d["match_ids"]),
        name=d["name"],
        best_of=d.get("best_of"),
    )


def _config_to_dict(config: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in config.items():
        if isinstance(value, PairingMethod):
            out[key] = value.value
        elif isinstance(value, (PointsSystem, CrossDivision, Matchups, Calendar)):
            out[key] = value.to_spec()
        else:
            out[key] = value
    return out


def _config_from_dict(config: dict[str, Any]) -> dict[str, Any]:
    out = dict(config)
    # 'pairing_method' is the only enum-typed config key (Swiss).
    pm = out.get("pairing_method")
    if isinstance(pm, str):
        out["pairing_method"] = PairingMethod(pm)
    # 'points_system' is a PointsSystem dataclass stored as a flat dict.
    ps = out.get("points_system")
    if isinstance(ps, dict):
        out["points_system"] = PointsSystem.from_spec(ps)
    # 'cross_division' (league) is a CrossDivision dataclass stored as a flat dict.
    cd = out.get("cross_division")
    if isinstance(cd, dict):
        out["cross_division"] = CrossDivision.from_spec(cd)
    if isinstance(out.get("matchups"), dict):
        out["matchups"] = Matchups.from_spec(out["matchups"])
    if isinstance(out.get("calendar"), dict):
        out["calendar"] = Calendar.from_spec(out["calendar"])
    # The bye maps go from seed to count; JSON turns their int keys into strings.
    for key in ("bye_rounds", "bye_rounds_requested", "bye_rounds_added"):
        if isinstance(out.get(key), dict):
            out[key] = {int(seed): int(count) for seed, count in out[key].items()}
    return out


def bracket_to_dict(bracket: Bracket, *, include_events: bool = True) -> dict[str, Any]:
    """Serialize a Bracket to a plain dict. Any-typed ids are preserved as-is.

    ``include_events=False`` leaves the history out, for a caller that stores each event as its
    own row: the board then stays the same size however long the season runs. ``seq`` is kept,
    so the next operation numbers its event correctly. See :func:`bracket_from_dict` for loading
    it back, and for which operations need some of the history given back to them.
    """
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "format": bracket.format,
        "state": bracket.state.value,
        "participants": [_participant_to_dict(p) for p in bracket.participants],
        "matches": [_match_to_dict(m) for m in bracket.matches],
        "rounds": [_round_to_dict(r) for r in bracket.rounds],
        "config": _config_to_dict(bracket.config),
        "seq": bracket.seq,
    }
    if include_events:
        out["events"] = [_event_to_dict(e) for e in bracket.events]
    return out


def bracket_from_dict(
    data: dict[str, Any], *, events: list[dict[str, Any]] | None = None
) -> Bracket:
    """Reconstruct a Bracket from a dict produced by bracket_to_dict.

    ``events`` supplies the history for a board saved with ``include_events=False``: all of it,
    some of it, or none. Only ``reinstate`` reads the history, and it needs the ``withdraw`` and
    ``reinstate`` events; every other operation runs on a board loaded with none. After an
    operation, ``bracket.events`` past what was loaded are the new rows to store.
    """
    data = _upgrade(data)
    if events is not None and "events" in data:
        raise ValidationError(
            "This payload already carries its history; pass events= only for a board saved "
            "with include_events=False."
        )
    raw = events if events is not None else data.get("events", [])
    history = sorted((_event_from_dict(e) for e in raw), key=lambda e: e.seq)
    seq = _loaded_seq(data, history)
    bracket = Bracket(
        format=data["format"],
        state=BracketState(data["state"]),
        participants=[_participant_from_dict(p) for p in data["participants"]],
        matches=[_match_from_dict(m) for m in data["matches"]],
        rounds=[_round_from_dict(r) for r in data["rounds"]],
        config=_config_from_dict(data.get("config", {})),
        events=history,
        seq=seq,
    )
    _coerce_bracket_stat_ids(bracket)
    return bracket


def _loaded_seq(data: dict[str, Any], history: list[Event]) -> int:
    """The stored ``seq``, or for a payload from before it was stored, the last event's."""
    last = history[-1].seq if history else 0
    stored = data.get("seq")
    if stored is None:
        return last
    if last > int(stored):
        raise ValidationError(
            f"Event {last} is newer than the board it was loaded with (seq {stored}): the events "
            "and the board come from different versions."
        )
    return int(stored)


def _slotref_to_dict(s: SlotRef) -> dict[str, Any]:
    out: dict[str, Any] = {"phase": s.phase, "place": s.place, "group": s.group}
    if s.nth is not None:
        out["nth"] = s.nth
    if s.conference is not None:
        out["conference"] = s.conference
    if s.after:
        out["after"] = s.after
    return out


def _slotref_from_dict(d: dict[str, Any]) -> SlotRef:
    return SlotRef(
        phase=d["phase"], place=d["place"], group=d.get("group"), nth=d.get("nth"),
        conference=d.get("conference"), after=d.get("after", 0),
    )


def _qualification_to_dict(q: Qualification) -> dict[str, Any]:
    out = {"sources": [_slotref_to_dict(s) for s in q.sources], "seeding": q.seeding}
    if q.spares:
        out["spares"] = [_slotref_to_dict(s) for s in q.spares]
    return out


def _qualification_from_dict(d: dict[str, Any]) -> Qualification:
    return Qualification(
        sources=[_slotref_from_dict(s) for s in d["sources"]],
        seeding=d.get("seeding", "snake"),
        spares=[_slotref_from_dict(s) for s in d.get("spares", [])],
    )


def _phase_to_dict(p: Phase, include_events: bool = True) -> dict[str, Any]:
    return {
        "id": p.id,
        "format": p.format,
        "config": _config_to_dict(p.config),
        "groups": p.groups,
        "group_assignment": copy.deepcopy(p.group_assignment),
        "state": p.state.value,
        "entrants": None if p.entrants is None else _qualification_to_dict(p.entrants),
        "brackets": [bracket_to_dict(b, include_events=include_events) for b in p.brackets],
    }


def _phase_from_dict(
    d: dict[str, Any], phase_events: dict[tuple[str, int], list[dict[str, Any]]] | None = None
) -> Phase:
    entrants = d.get("entrants")
    given = phase_events or {}
    return Phase(
        id=d["id"],
        format=d["format"],
        config=_config_from_dict(d.get("config", {})),
        entrants=None if entrants is None else _qualification_from_dict(entrants),
        groups=d.get("groups", 1),
        group_assignment=copy.deepcopy(d.get("group_assignment", "snake")),
        brackets=[
            bracket_from_dict(b, events=given.get((d["id"], i)))
            for i, b in enumerate(d.get("brackets", []))
        ],
        state=BracketState(d["state"]),
    )


def tournament_to_dict(tournament: Tournament, *, include_events: bool = True) -> dict[str, Any]:
    """Serialize a Tournament (all phases and their brackets) to a plain dict.

    ``include_events=False`` leaves out the tournament's history and every phase bracket's, as
    :func:`bracket_to_dict` does for one bracket.
    """
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "participants": [_participant_to_dict(p) for p in tournament.participants],
        "config": _config_to_dict(tournament.config),
        "phases": [_phase_to_dict(p, include_events) for p in tournament.phases],
        "seq": tournament.seq,
    }
    if include_events:
        out["events"] = [_event_to_dict(e) for e in tournament.events]
    return out


def tournament_from_dict(
    data: dict[str, Any],
    *,
    events: list[dict[str, Any]] | None = None,
    phase_events: dict[tuple[str, int], list[dict[str, Any]]] | None = None,
) -> Tournament:
    """Reconstruct a Tournament from a dict produced by tournament_to_dict.

    For a payload saved with ``include_events=False``: ``events`` is the tournament's own
    history, and ``phase_events`` each phase bracket's, keyed by ``(phase id, group index)``.
    Both are optional, as for :func:`bracket_from_dict`.
    """
    data = _upgrade(data)
    if events is not None and "events" in data:
        raise ValidationError(
            "This payload already carries its history; pass events= only for a tournament "
            "saved with include_events=False."
        )
    raw = events if events is not None else data.get("events", [])
    history = sorted((_event_from_dict(e) for e in raw), key=lambda e: e.seq)
    return Tournament(
        phases=[_phase_from_dict(p, phase_events) for p in data["phases"]],
        participants=[_participant_from_dict(p) for p in data["participants"]],
        config=_config_from_dict(data.get("config", {})),
        events=history,
        seq=_loaded_seq(data, history),
    )


def _json_default(obj: Any) -> Any:
    if isinstance(obj, UUID):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


_UUID_IDS = "uuid_ids"
"""JSON-only key: the stringified participant ids that were UUIDs, so loading restores them."""


def _mark_uuid_ids(data: dict[str, Any], participants: list[Participant]) -> dict[str, Any]:
    uuids = sorted(str(p.id) for p in participants if isinstance(p.id, UUID))
    if uuids:
        data[_UUID_IDS] = uuids
    return data


def _restore_uuid_ids(data: Any) -> Any:
    """Turn stringified UUID participant ids back into UUIDs, wherever the payload names them.

    JSON has no UUID type, so ``*_to_json`` stringifies them and lists which ones it did. Ids
    appear in many places (slots, winners, stat keys, division rosters, event data), so this
    walks the whole payload rather than naming each place: a new field that carries an id is
    then covered without anyone remembering to add it here. Display names are left alone.
    """
    if not isinstance(data, dict) or _UUID_IDS not in data:
        return data
    known = {s: UUID(s) for s in data.pop(_UUID_IDS)}

    def walk(node: Any, key: Any = None) -> Any:
        if isinstance(node, str):
            return node if key == "name" else known.get(node, node)
        if isinstance(node, list):
            return [walk(v, key) for v in node]
        if isinstance(node, dict):
            return {known.get(k, k) if isinstance(k, str) else k: walk(v, k) for k, v in node.items()}
        return node

    return walk(data)


def bracket_to_json(bracket: Bracket, *, include_events: bool = True) -> str:
    """Serialize a Bracket to a JSON string. UUID ids are stringified and restored on load."""
    data = _mark_uuid_ids(
        bracket_to_dict(bracket, include_events=include_events), bracket.participants
    )
    return json.dumps(data, default=_json_default)


def bracket_from_json(json_str: str) -> Bracket:
    """Reconstruct a Bracket from a JSON string produced by bracket_to_json."""
    return bracket_from_dict(_restore_uuid_ids(json.loads(json_str)))


def tournament_to_json(tournament: Tournament, *, include_events: bool = True) -> str:
    """Serialize a Tournament to a JSON string. UUID ids are stringified and restored on load."""
    data = _mark_uuid_ids(
        tournament_to_dict(tournament, include_events=include_events), tournament.participants
    )
    return json.dumps(data, default=_json_default)


def tournament_from_json(json_str: str) -> Tournament:
    """Reconstruct a Tournament from a JSON string produced by tournament_to_json."""
    return tournament_from_dict(_restore_uuid_ids(json.loads(json_str)))
