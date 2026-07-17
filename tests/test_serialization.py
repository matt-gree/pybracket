from __future__ import annotations

import uuid

import pybracket as pb
import pytest

from tests.helpers import make_participants, simulate


def _make(fmt: str) -> pb.Bracket:
    players = make_participants(8)
    if fmt == "single_elim":
        return pb.generate_single_elim(players, third_place_match=True)
    if fmt == "double_elim":
        return pb.generate_double_elim(players)
    if fmt == "round_robin":
        return pb.generate_round_robin(players)
    if fmt == "swiss":
        return pb.generate_swiss(players)
    if fmt == "gauntlet":
        return pb.generate_gauntlet(players, style="single")
    raise AssertionError(fmt)


FORMATS = ["single_elim", "double_elim", "round_robin", "swiss", "gauntlet"]


@pytest.mark.parametrize("fmt", FORMATS)
def test_dict_round_trip(fmt: str) -> None:
    bracket = _make(fmt)
    assert pb.bracket_from_dict(pb.bracket_to_dict(bracket)) == bracket


@pytest.mark.parametrize("fmt", FORMATS)
def test_json_round_trip(fmt: str) -> None:
    bracket = _make(fmt)
    assert pb.bracket_from_json(pb.bracket_to_json(bracket)) == bracket


@pytest.mark.parametrize("fmt", FORMATS)
def test_mid_tournament_round_trip(fmt: str) -> None:
    bracket = _make(fmt)
    m = pb.get_ready_matches(bracket)[0]
    bracket = pb.report_result(bracket, m.id, m.participant1_id, metadata={"game": 7})
    assert pb.bracket_from_dict(pb.bracket_to_dict(bracket)) == bracket


@pytest.mark.parametrize("fmt", ["single_elim", "double_elim", "round_robin"])
def test_completed_round_trip(fmt: str) -> None:
    bracket = simulate(_make(fmt))
    assert pb.bracket_from_dict(pb.bracket_to_dict(bracket)) == bracket


def test_int_ids_survive_json() -> None:
    bracket = pb.generate_single_elim(make_participants(8))
    restored = pb.bracket_from_json(pb.bracket_to_json(bracket))
    assert [p.id for p in restored.participants] == [p.id for p in bracket.participants]


def test_str_ids_survive_dict() -> None:
    players = [pb.Participant(id=f"team-{i}", seed=i, name=f"T{i}") for i in range(1, 9)]
    bracket = pb.generate_single_elim(players)
    restored = pb.bracket_from_dict(pb.bracket_to_dict(bracket))
    assert restored == bracket
    assert all(isinstance(p.id, str) for p in restored.participants)


def test_uuid_ids_survive_dict() -> None:
    players = [pb.Participant(id=uuid.uuid4(), seed=i, name=f"U{i}") for i in range(1, 9)]
    bracket = pb.generate_single_elim(players)
    restored = pb.bracket_from_dict(pb.bracket_to_dict(bracket))
    assert restored == bracket
    assert all(isinstance(p.id, uuid.UUID) for p in restored.participants)


def test_uuid_ids_serialize_to_json() -> None:
    # UUID ids are not JSON-native; bracket_to_json stringifies them via _json_default.
    players = [pb.Participant(id=uuid.uuid4(), seed=i, name=f"U{i}") for i in range(1, 5)]
    bracket = pb.generate_single_elim(players)
    text = pb.bracket_to_json(bracket)
    assert str(players[0].id) in text
    restored = pb.bracket_from_json(text)
    # Ids come back as strings (JSON has no UUID type); structure is otherwise preserved.
    assert {str(p.id) for p in players} == {p.id for p in restored.participants}


def test_swiss_pairing_method_round_trips() -> None:
    bracket = pb.generate_swiss(make_participants(8), pairing_method=pb.PairingMethod.DUTCH)
    restored = pb.bracket_from_dict(pb.bracket_to_dict(bracket))
    assert restored.config["pairing_method"] is pb.PairingMethod.DUTCH
    assert restored == bracket


def test_payloads_carry_the_schema_version() -> None:
    bracket = _make("single_elim")
    assert pb.bracket_to_dict(bracket)["schema_version"] == pb.SCHEMA_VERSION
    tournament = pb.generate_tournament(
        make_participants(8), [pb.PhaseSpec("main", "single_elim")]
    )
    assert pb.tournament_to_dict(tournament)["schema_version"] == pb.SCHEMA_VERSION


def test_unstamped_payload_loads_as_v1() -> None:
    # Payloads written before versioning have no stamp; they are structurally v1.
    bracket = _make("double_elim")
    data = pb.bracket_to_dict(bracket)
    del data["schema_version"]
    assert pb.bracket_from_dict(data) == bracket


@pytest.mark.parametrize("version", [pb.SCHEMA_VERSION + 1, 99])
def test_newer_payload_is_rejected_rather_than_misread(version: int) -> None:
    data = pb.bracket_to_dict(_make("swiss"))
    data["schema_version"] = version
    with pytest.raises(pb.ValidationError, match="Unsupported schema_version"):
        pb.bracket_from_dict(data)


def test_newer_tournament_payload_is_rejected() -> None:
    tournament = pb.generate_tournament(
        make_participants(8), [pb.PhaseSpec("main", "single_elim")]
    )
    data = pb.tournament_to_dict(tournament)
    data["schema_version"] = 99
    with pytest.raises(pb.ValidationError, match="Unsupported schema_version"):
        pb.tournament_from_dict(data)


def test_uuid_ids_with_reported_stats_round_trip_json() -> None:
    # json.dumps' default= hook never sees dict *keys*, so UUID-keyed stat dicts need the
    # serializer to stringify them itself — ids are documented as "int, UUID, str".
    ids = [uuid.UUID(int=i) for i in range(1, 5)]
    players = [
        pb.Participant(id=u, seed=i + 1, name=f"P{i + 1}") for i, u in enumerate(ids)
    ]
    b = pb.generate_single_elim(players)
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id, stats={"runs": (3, 1)})

    back = pb.bracket_from_json(pb.bracket_to_json(b))
    # UUIDs stringify on the way out (documented), and stat keys follow the participant ids.
    assert [p.id for p in back.participants] == [str(u) for u in ids]
    done = next(x for x in back.matches if x.id == m.id)
    assert done.stats["runs"][str(m.participant1_id)] == 3.0
    pb.get_standings(back)
