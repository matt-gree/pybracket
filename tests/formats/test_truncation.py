"""Truncated single-elimination (qualifier brackets that stop at a power-of-two top-N)."""

from __future__ import annotations

from collections import Counter

import pybracket as pb
import pytest

from tests.helpers import lower_seed_wins, make_participants, simulate


def test_truncated_to_eight_plays_one_round() -> None:
    bracket = pb.generate_single_elim(make_participants(16), survivors=8)
    assert [r.name for r in bracket.rounds] == ["Round 1"]
    assert len(bracket.matches) == 8
    assert bracket.config["truncated_to"] == 8

    bracket = simulate(bracket)
    assert pb.is_complete(bracket)
    assert pb.get_winner(bracket) is None  # co-survivors, no champion

    labels = Counter(p.position_label for p in pb.get_placements(bracket))
    assert labels == {"Top 8": 8, "Top 16": 8}


def test_truncated_to_four_plays_two_rounds() -> None:
    bracket = simulate(pb.generate_single_elim(make_participants(16), survivors=4))
    labels = Counter(p.position_label for p in pb.get_placements(bracket))
    assert labels == {"Top 4": 4, "Top 8": 4, "Top 16": 8}


def test_survivors_ranked_by_seed() -> None:
    # lower_seed_wins -> seeds 1..8 survive; they should rank 1..8 by seed.
    bracket = simulate(pb.generate_single_elim(make_participants(16), survivors=8))
    survivors = [p for p in pb.get_placements(bracket) if p.position_label == "Top 8"]
    survivors.sort(key=lambda p: p.position)
    assert [p.participant_id for p in survivors] == [1, 2, 3, 4, 5, 6, 7, 8]


def test_no_champion_round_name_for_truncated_last_round() -> None:
    # The single played round of a 16-field qualifier is "Round 1", never "Final".
    bracket = pb.generate_single_elim(make_participants(16), survivors=8)
    assert all(r.name != "Final" for r in bracket.rounds)


def test_serialization_preserves_truncation() -> None:
    bracket = simulate(pb.generate_single_elim(make_participants(8), survivors=4))
    restored = pb.bracket_from_json(pb.bracket_to_json(bracket))
    assert restored.config["truncated_to"] == 4
    assert pb.get_winner(restored) is None
    labels = Counter(p.position_label for p in pb.get_placements(restored))
    assert labels == {"Top 4": 4, "Top 8": 4}


@pytest.mark.parametrize("bad", [3, 5, 1, 16, 32])
def test_invalid_survivors_rejected(bad: int) -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_single_elim(make_participants(16), survivors=bad)


def test_survivors_with_byes() -> None:
    # Seeds 1 to 4 rest while the other eight play for the last four places.
    bracket = simulate(pb.generate_single_elim(make_participants(12), survivors=8))
    assert [p.participant_id for p in pb.get_placements(bracket)][:8] == list(range(1, 9))
    with pytest.raises(pb.ValidationError):
        pb.generate_double_elim(make_participants(12), survivors=8)


def test_survivors_incompatible_with_third_place() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_single_elim(make_participants(16), survivors=8, third_place_match=True)


def test_survivors_incompatible_with_bye_rounds() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_single_elim(
            make_participants(8), survivors=4, bye_rounds={1: 1, 2: 1, 3: 1, 4: 1}
        )


def test_survivors_incompatible_with_protected_seeds() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_single_elim(make_participants(16), survivors=8, protected_seeds=2)


# --------------------------------------------------------------------------------------
# Double elimination — truncation to the losers-bracket round boundaries
# --------------------------------------------------------------------------------------

from pybracket.models.enums import BracketSide  # noqa: E402


def higher_seed_wins(bracket: pb.Bracket, match: pb.Match) -> int:
    p1 = pb.get_participant(bracket, match.participant1_id)
    p2 = pb.get_participant(bracket, match.participant2_id)
    return max((p1, p2), key=lambda p: p.seed).id


def _matchups(bracket: pb.Bracket) -> Counter[frozenset[int]]:
    """Multiset of played matchups keyed by the pair of seeds involved."""
    seed = {p.id: p.seed for p in bracket.participants}
    return Counter(
        frozenset((seed[m.participant1_id], seed[m.participant2_id]))
        for m in bracket.matches
        if m.winner_id is not None
    )


@pytest.mark.parametrize(
    "size, expected",
    [
        (4, [3, 2]),
        (8, [6, 4, 3, 2]),
        (16, [12, 8, 6, 4, 3, 2]),
        (32, [24, 16, 12, 8, 6, 4, 3, 2]),
    ],
)
def test_survivor_options(size: int, expected: list[int]) -> None:
    assert pb.double_elim_survivor_options(size) == expected


@pytest.mark.parametrize("size", [3, 6, 12, 20])
def test_survivor_options_empty_for_non_power_of_two(size: int) -> None:
    assert pb.double_elim_survivor_options(size) == []


@pytest.mark.parametrize("size", [4, 8, 16])
def test_truncated_de_stops_with_n_survivors_and_no_champion(size: int) -> None:
    for n in pb.double_elim_survivor_options(size):
        bracket = simulate(pb.generate_double_elim(make_participants(size), survivors=n))
        assert pb.is_complete(bracket)
        assert pb.get_winner(bracket) is None
        assert not any(m.bracket_side is BracketSide.GRAND_FINAL for m in bracket.matches)
        survivors = [p for p in pb.get_placements(bracket) if p.position_label == f"Top {n}"]
        assert len(survivors) == n
        placements = pb.get_placements(bracket)
        assert len({p.participant_id for p in placements}) == size


@pytest.mark.parametrize("size", [4, 8, 16])
@pytest.mark.parametrize("decide", [lower_seed_wins, higher_seed_wins])
def test_truncated_play_is_a_prefix_of_full_play(size: int, decide) -> None:
    """A truncated double-elim plays a sub-multiset of the full bracket's matchups under the
    same decision function — it never invents a pairing the full bracket would not produce."""
    full = _matchups(simulate(pb.generate_double_elim(make_participants(size)), decide))
    for n in pb.double_elim_survivor_options(size):
        trunc = _matchups(simulate(pb.generate_double_elim(make_participants(size), survivors=n), decide))
        assert all(full[pair] >= count for pair, count in trunc.items()), (
            f"size={size} n={n} produced a matchup the full bracket does not"
        )


def test_co_survivors_rank_winners_bracket_before_losers_bracket() -> None:
    # Chalk: WB survivors are seeds 1,2 (no losses); LB survivors 3,4 (one loss). WB tier first.
    bracket = simulate(pb.generate_double_elim(make_participants(8), survivors=4))
    top = [p.participant_id for p in sorted(pb.get_placements(bracket), key=lambda p: p.position)[:4]]
    assert top == [1, 2, 3, 4]


def test_co_survivors_winners_tier_first_under_upsets() -> None:
    bracket = simulate(pb.generate_double_elim(make_participants(8), survivors=4), higher_seed_wins)
    wb_ids = {
        m.winner_id
        for m in bracket.matches
        if m.bracket_side is BracketSide.WINNERS and m.next_winner_match_id is None
    }
    top = [p.participant_id for p in sorted(pb.get_placements(bracket), key=lambda p: p.position)[:4]]
    assert set(top[: len(wb_ids)]) == wb_ids  # winners-bracket survivors take the leading slots


def test_truncated_de_serialization_round_trip() -> None:
    bracket = simulate(pb.generate_double_elim(make_participants(8), survivors=4))
    restored = pb.bracket_from_json(pb.bracket_to_json(bracket))
    assert restored.config["truncated_to"] == 4
    assert pb.get_winner(restored) is None
    labels = Counter(p.position_label for p in pb.get_placements(restored))
    assert labels["Top 4"] == 4


@pytest.mark.parametrize("bad", [1, 5, 7, 8, 16])
def test_invalid_de_survivors_rejected(bad: int) -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_double_elim(make_participants(8), survivors=bad)


def test_de_survivors_requires_power_of_two_field() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_double_elim(make_participants(12), survivors=8)  # 12 -> byes


def test_de_survivors_incompatible_with_bye_rounds() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_double_elim(
            make_participants(8), survivors=4, bye_rounds={1: 1, 2: 1, 3: 1, 4: 1}
        )


def test_de_survivors_incompatible_with_protected_seeds() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_double_elim(make_participants(8), survivors=4, protected_seeds=2)
