"""The models' own ``__deepcopy__`` (models/_copy.py) is as safe as the generic one.

Every operation copies its input and edits the copy, so an old and a new bracket must share no
mutable object. The structure-aware copies are fast because they know each model's fields, which
also means a new mutable field can be forgotten. ``test_nothing_mutable_is_shared`` walks both
object graphs and fails on any shared list, dict or dataclass, so a forgotten field fails here
(an untouched ``default_factory`` list is a distinct object, and would be caught shared).
"""

from __future__ import annotations

import copy
import dataclasses
from typing import Any
from uuid import uuid4

import pybracket as pb
import pytest
from pybracket import Audit, Bracket, Event, Game, Match, Participant, Round

from tests.helpers import make_participants, simulate

_IMMUTABLE = (int, float, str, bool, type(None), bytes)


def _mutables(obj: Any, seen: dict[int, Any]) -> None:
    """Every mutable object reachable from ``obj``, by id. Frozen events are skipped by design."""
    if isinstance(obj, _IMMUTABLE) or id(obj) in seen:
        return
    if isinstance(obj, Event):
        return  # frozen and append-only: shared between versions on purpose
    if isinstance(obj, (list, dict, set)) or (
        dataclasses.is_dataclass(obj) and not obj.__dataclass_params__.frozen  # type: ignore[attr-defined]
    ):
        seen[id(obj)] = obj
    if isinstance(obj, dict):
        for k, v in obj.items():
            _mutables(k, seen)
            _mutables(v, seen)
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for v in obj:
            _mutables(v, seen)
    elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        for f in dataclasses.fields(obj):
            _mutables(getattr(obj, f.name), seen)


def _shared(a: Any, b: Any) -> list[Any]:
    left: dict[int, Any] = {}
    right: dict[int, Any] = {}
    _mutables(a, left)
    _mutables(b, right)
    return [left[i] for i in left.keys() & right.keys()]


def _busy_bracket() -> Bracket:
    """A bracket with every field set, nested scratch included."""
    b = pb.generate_round_robin(make_participants(4, stats={1: {"rating": 1500, "tags": ["a"]}}))
    m = pb.get_ready_matches(b)[0]
    b = pb.report_game(
        b,
        m.id,
        m.participant1_id,
        stats={"runs": (3, 1)},
        metadata={"game_id": 7, "nested": {"x": [1, 2]}},
        audit=Audit(by=1, at="2026-01-01", note={"why": "test"}),
    )
    b.matches[0].metadata = {"plain": 1, "list": [1, 2, 3]}
    b.config["scratch"] = {"deep": [1, {"deeper": 2}]}
    return b


def test_nothing_mutable_is_shared() -> None:
    b = _busy_bracket()
    c = copy.deepcopy(b)
    assert c == b
    assert _shared(b, c) == []


def test_the_check_catches_a_shallow_copy() -> None:
    """Guard the guard: a copy that forgets a field must fail the check above."""
    b = _busy_bracket()
    assert _shared(b, copy.copy(b))
    m = b.matches[0]
    assert _shared(m, copy.copy(m))


def test_every_model_copies_its_own_mutable_fields() -> None:
    """Each model on its own, every field at a non-default value."""
    game = Game(1, 1, 2, stats={"runs": {1: 3.0}}, metadata={"k": [1]})
    match = Match(
        1, 1, pb.BracketSide.WINNERS, 1, 2, None, None, None, None, None,
        pb.MatchStatus.READY, best_of=3, metadata={"k": 1}, games=[game],
        stats={"runs": {1: 1.0}},
    )
    objects: list[Any] = [
        game,
        match,
        Participant(1, 1, "A", stats={"rating": 1.0, "nested": {"x": 1}}, withdrawn=True),
        Round(1, pb.BracketSide.WINNERS, [1, 2], "Round 1", best_of=3),
    ]
    for obj in objects:
        clone = copy.deepcopy(obj)
        assert clone == obj
        assert _shared(obj, clone) == [], type(obj).__name__


def test_history_entries_are_shared_but_the_list_is_not() -> None:
    b = _busy_bracket()
    c = copy.deepcopy(b)
    assert c.events is not b.events
    assert all(x is y for x, y in zip(c.events, b.events, strict=True))
    assert all(e.__dataclass_params__.frozen for e in c.events)  # type: ignore[attr-defined]


def test_uuid_ids_copy_cheaply_and_correctly() -> None:
    ids = [uuid4() for _ in range(4)]
    players = [Participant(pid, i + 1, f"P{i}") for i, pid in enumerate(ids)]
    b = pb.generate_round_robin(players)
    m = pb.get_ready_matches(b)[0]
    b = pb.report_result(b, m.id, m.participant1_id, stats={"runs": (2, 1)})
    c = copy.deepcopy(b)
    assert c == b
    assert _shared(b, c) == []


def test_memo_keeps_aliasing_in_a_tournament() -> None:
    t = pb.generate_tournament(make_participants(8), phases=[pb.PhaseSpec("main", "single_elim")])
    holder = {"a": t.phases[0].brackets[0], "b": t.phases[0].brackets[0]}
    clone = copy.deepcopy(holder)
    assert clone["a"] is clone["b"]
    assert clone["a"] is not holder["a"]


@pytest.mark.parametrize(
    "build",
    [
        lambda: pb.generate_double_elim(make_participants(8)),
        lambda: pb.generate_swiss(make_participants(8), rounds=3),
        lambda: pb.generate_league(make_participants(6), divisions=2),
    ],
)
def test_a_played_bracket_copies_equal(build: Any) -> None:
    b = simulate(build(), advance_swiss=True)
    c = copy.deepcopy(b)
    assert c == b
    assert pb.bracket_to_dict(c) == pb.bracket_to_dict(b)
    assert _shared(b, c) == []
