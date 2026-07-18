from __future__ import annotations

from pybracket.pairing.buchholz import buchholz_fold_pairings, fold_order

from tests.helpers import make_participants


def test_fold_pairs_hardest_schedule_against_easiest() -> None:
    participants = make_participants(8)
    scores = {p.id: 1.0 for p in participants}  # one score group
    difficulty = {1: 0, 2: 0, 3: 9, 4: 1, 5: 6, 6: 2, 7: 3, 8: 5}
    # Difficulty order: 3, 5, 8, 7, 6, 4, then 1, 2 (tie broken by seed).
    pairings, bye = buchholz_fold_pairings(
        participants, scores, set(), set(), difficulty=difficulty
    )
    assert bye is None
    assert pairings == [(3, 2), (5, 1), (8, 4), (7, 6)]


def test_fold_respects_rematch_history() -> None:
    participants = make_participants(8)
    scores = {p.id: 1.0 for p in participants}
    difficulty = {1: 0, 2: 0, 3: 9, 4: 1, 5: 6, 6: 2, 7: 3, 8: 5}
    played = {frozenset((3, 2))}
    pairings, _ = buchholz_fold_pairings(
        participants, scores, played, set(), difficulty=difficulty
    )
    assert frozenset((3, 2)) not in {frozenset(p) for p in pairings}
    assert len(pairings) == 4


def test_fold_stays_within_score_groups() -> None:
    participants = make_participants(8)
    scores = {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0, 5: 0.0, 6: 0.0, 7: 0.0, 8: 0.0}
    difficulty = dict.fromkeys(range(1, 9), 0.0)
    pairings, _ = buchholz_fold_pairings(
        participants, scores, set(), set(), difficulty=difficulty
    )
    for a, b in pairings:
        assert scores[a] == scores[b]


def test_odd_group_downfloats_its_lowest_difficulty_member() -> None:
    participants = make_participants(6)
    scores = {1: 1.0, 2: 1.0, 3: 1.0, 4: 0.0, 5: 0.0, 6: 0.0}
    difficulty = {1: 2.0, 2: 1.0, 3: 3.0, 4: 0.0, 5: 0.0, 6: 0.0}
    pairings, _ = buchholz_fold_pairings(
        participants, scores, set(), set(), difficulty=difficulty
    )
    # 1-win group ordered 3, 1, 2 -> 2 floats down; fold pairs (3, 1).
    assert (3, 1) in pairings
    floated = next(p for p in pairings if 2 in p)
    other = floated[0] if floated[1] == 2 else floated[1]
    assert scores[other] == 0.0


def test_odd_field_bye_goes_to_lowest_without_one() -> None:
    participants = make_participants(7)
    scores = {p.id: 0.0 for p in participants}
    pairings, bye = buchholz_fold_pairings(
        participants, scores, set(), {7}, difficulty={}
    )
    assert bye == 6  # 7 already had one; 6 is the lowest-ranked without
    assert len(pairings) == 3


def test_fold_order_shape() -> None:
    members = make_participants(5)
    assert fold_order(members) == [1, 5, 2, 4, 3]
