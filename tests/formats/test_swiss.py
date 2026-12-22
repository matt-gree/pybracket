from __future__ import annotations

import math

import pybracket as pb
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pybracket import MatchStatus, PairingMethod
from pybracket.tiebreakers.base import StandingsContext

from tests.helpers import make_participants


def _play_round(bracket: pb.Bracket) -> pb.Bracket:
    for m in pb.get_ready_matches(bracket):
        bracket = pb.report_result(bracket, m.id, min(m.participant1_id, m.participant2_id))
    return bracket


def _run_full_swiss(n: int, method: PairingMethod) -> pb.Bracket:
    bracket = pb.generate_swiss(make_participants(n), pairing_method=method)
    bracket = _play_round(bracket)
    while not pb.is_complete(bracket):
        bracket = pb.advance_swiss_round(bracket)
        bracket = _play_round(bracket)
    return bracket


@pytest.mark.parametrize("n", range(2, 257))
def test_recommend_swiss_rounds(n: int) -> None:
    assert pb.recommend_swiss_rounds(n) == math.ceil(math.log2(n))


@pytest.mark.parametrize("method", [PairingMethod.MONRAD, PairingMethod.DUTCH])
@pytest.mark.parametrize("n", [4, 8, 16, 32])
def test_no_rematches(n: int, method: PairingMethod) -> None:
    bracket = _run_full_swiss(n, method)
    pairs: list[frozenset[int]] = []
    for m in bracket.matches:
        if m.participant1_id is not None and m.participant2_id is not None:
            pairs.append(frozenset((m.participant1_id, m.participant2_id)))
    assert len(pairs) == len(set(pairs)), "a pairing was repeated"


@pytest.mark.parametrize("method", [PairingMethod.MONRAD, PairingMethod.DUTCH])
def test_bye_rotation_no_double_byes(method: PairingMethod) -> None:
    bracket = _run_full_swiss(5, method)
    bye_recipients = [
        m.winner_id for m in bracket.matches if m.status is MatchStatus.BYE
    ]
    assert len(bye_recipients) == len(set(bye_recipients)), "a player received two byes"


def test_bye_scores_as_a_win_in_standings() -> None:
    """The decade-old Challonge complaint, pinned the right way round: a Swiss bye is a
    full-point win (FIDE full-point bye; MTG scores a bye 2-0), not a zero. No opponent is
    recorded, so Buchholz/head-to-head never see it.
    """
    bracket = pb.generate_swiss(make_participants(5), rounds=3)
    bye_pid = next(m.winner_id for m in bracket.matches if m.status is MatchStatus.BYE)
    bracket = _play_round(bracket)
    standing = next(s for s in pb.get_standings(bracket) if s.participant_id == bye_pid)
    assert standing.wins == 1
    assert standing.losses == 0
    assert standing.advancement_type_counts.get(pb.AdvancementType.BYE) == 1


@pytest.mark.parametrize("method", [PairingMethod.MONRAD, PairingMethod.DUTCH])
def test_bye_recipient_pairs_into_the_winners_group(method: PairingMethod) -> None:
    """Round 2 must treat the round-1 bye recipient as a 1-0 player. With 7 players the
    1-win group is even (three winners plus the bye recipient) and none of them have met,
    so the recipient's round-2 opponent must be a round-1 winner — under the old
    bye-scores-zero behaviour they sat in the 0-win group and drew a round-1 loser.
    """
    bracket = pb.generate_swiss(make_participants(7), rounds=3, pairing_method=method)
    bye_pid = next(m.winner_id for m in bracket.matches if m.status is MatchStatus.BYE)
    bracket = _play_round(bracket)
    winners = {m.winner_id for m in bracket.matches if m.status is MatchStatus.COMPLETED}
    bracket = pb.advance_swiss_round(bracket)
    opponent = next(
        m.participant2_id if m.participant1_id == bye_pid else m.participant1_id
        for m in bracket.matches
        if m.round_number == 2
        and m.participant2_id is not None
        and bye_pid in (m.participant1_id, m.participant2_id)
    )
    assert opponent in winners, "bye recipient was paired against a round-1 loser"


def test_buchholz_method_opens_with_a_seed_split_then_folds_groups() -> None:
    """CS2-Major shape: round 1 is a Dutch seed split (1v5, 2v6, ...); round 2 orders each
    score group by Buchholz and pairs its ends inward. After a chalk round 1 every Buchholz
    ties at zero, so the fold is by seed: winners (1,4),(2,3), losers (5,8),(6,7).
    """
    bracket = pb.generate_swiss(
        make_participants(8), rounds=3, pairing_method=PairingMethod.BUCHHOLZ
    )
    r1 = {
        frozenset((m.participant1_id, m.participant2_id))
        for m in bracket.matches
        if m.round_number == 1
    }
    assert r1 == {frozenset(p) for p in [(1, 5), (2, 6), (3, 7), (4, 8)]}
    bracket = _play_round(bracket)
    bracket = pb.advance_swiss_round(bracket)
    r2 = {
        frozenset((m.participant1_id, m.participant2_id))
        for m in bracket.matches
        if m.round_number == 2
    }
    assert r2 == {frozenset(p) for p in [(1, 4), (2, 3), (5, 8), (6, 7)]}


def test_buchholz_method_full_run_no_rematches() -> None:
    bracket = _run_full_swiss(16, PairingMethod.BUCHHOLZ)
    pairs = [
        frozenset((m.participant1_id, m.participant2_id))
        for m in bracket.matches
        if m.participant1_id is not None and m.participant2_id is not None
    ]
    assert len(pairs) == len(set(pairs)), "a pairing was repeated"
    assert pb.is_complete(bracket)


def test_accelerated_rounds_pair_within_halves_then_release() -> None:
    """FIDE acceleration: with the top half carrying a virtual win, round 1 pairs quarter 1
    vs quarter 2 and quarter 3 vs quarter 4 instead of halving the whole field. From round
    2 (acceleration over) scores are real again — and standings never saw the virtual win.
    """
    bracket = pb.generate_swiss(make_participants(8), rounds=3, accelerated_rounds=1)
    r1 = {
        frozenset((m.participant1_id, m.participant2_id))
        for m in bracket.matches
        if m.round_number == 1
    }
    assert r1 == {frozenset(p) for p in [(1, 3), (2, 4), (5, 7), (6, 8)]}
    bracket = _play_round(bracket)
    for s in pb.get_standings(bracket):
        assert s.wins + s.losses == 1  # real results only, no phantom virtual points
    bracket = pb.advance_swiss_round(bracket)
    winners = {1, 2, 5, 6}  # _play_round gives each match to the lower id
    r2_groups = [
        {m.participant1_id, m.participant2_id}
        for m in bracket.matches
        if m.round_number == 2
    ]
    for pair in r2_groups:
        assert pair <= winners or pair <= (set(range(1, 9)) - winners)


def test_accelerated_rounds_survive_serialization_and_regenerate() -> None:
    bracket = pb.generate_swiss(make_participants(8), rounds=3, accelerated_rounds=2)
    assert pb.bracket_from_json(pb.bracket_to_json(bracket)).config["accelerated_rounds"] == 2
    grown = pb.with_participants(bracket, make_participants(10))
    assert grown.config["accelerated_rounds"] == 2


def test_accelerated_rounds_must_be_non_negative() -> None:
    with pytest.raises(pb.ValidationError):
        pb.generate_swiss(make_participants(8), accelerated_rounds=-1)


def test_advance_raises_when_round_incomplete() -> None:
    bracket = pb.generate_swiss(make_participants(8))
    with pytest.raises(pb.SwissRoundIncompleteError):
        pb.advance_swiss_round(bracket)


def test_advance_twice_without_results_is_refused_and_pairs_nothing() -> None:
    """Regression guard for the duplicate-round bug (start.gg's Aug 2019 fix): advancing a
    second time while the freshly paired round is unplayed must refuse, not stack another
    round on top. The pre-existing test only covers advancing a bracket that was never played;
    this pins the case where an advance already succeeded.
    """
    bracket = pb.generate_swiss(make_participants(8), rounds=3)
    bracket = _play_round(bracket)
    bracket = pb.advance_swiss_round(bracket)
    assert max(m.round_number for m in bracket.matches) == 2

    before = len(bracket.matches)
    with pytest.raises(pb.SwissRoundIncompleteError):
        pb.advance_swiss_round(bracket)
    # The refusal must leave the bracket exactly as it was — no half-built round 3.
    assert len(bracket.matches) == before
    assert max(m.round_number for m in bracket.matches) == 2
    assert sum(1 for r in bracket.rounds if r.number == 2) == 1


def test_advance_raises_when_all_rounds_generated() -> None:
    bracket = pb.generate_swiss(make_participants(4), rounds=1)
    bracket = _play_round(bracket)
    assert pb.is_complete(bracket)
    with pytest.raises(pb.BracketStateError):
        pb.advance_swiss_round(bracket)


@pytest.mark.parametrize("method", [PairingMethod.MONRAD, PairingMethod.DUTCH])
def test_pairs_within_score_groups(method: PairingMethod) -> None:
    # After round 1, round 2 should pair players whose scores differ by at most one.
    bracket = pb.generate_swiss(make_participants(8), pairing_method=method)
    bracket = _play_round(bracket)
    bracket = pb.advance_swiss_round(bracket)
    ctx = StandingsContext(
        [m for m in bracket.matches if m.round_number == 1], [p.id for p in bracket.participants]
    )
    round2 = [m for m in bracket.matches if m.round_number == 2 and m.participant2_id is not None]
    for m in round2:
        assert abs(ctx.wins[m.participant1_id] - ctx.wins[m.participant2_id]) <= 1


def test_round_count_uses_recommendation() -> None:
    bracket = pb.generate_swiss(make_participants(8))
    assert bracket.config["rounds"] == 3


def test_explicit_round_count() -> None:
    bracket = pb.generate_swiss(make_participants(8), rounds=5)
    assert bracket.config["rounds"] == 5


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    n=st.sampled_from([4, 8, 16, 32]),
    method=st.sampled_from([PairingMethod.MONRAD, PairingMethod.DUTCH]),
    coin=st.lists(st.booleans(), min_size=200, max_size=200),
)
def test_no_rematches_with_random_results(
    n: int, method: PairingMethod, coin: list[bool]
) -> None:
    # Property: no pairing is ever repeated regardless of how results fall (invariant test).
    flips = iter(coin)

    def decide(bracket: pb.Bracket, match: pb.Match) -> int:
        try:
            pick_first = next(flips)
        except StopIteration:
            pick_first = True
        return match.participant1_id if pick_first else match.participant2_id

    bracket = pb.generate_swiss(make_participants(n), pairing_method=method)
    while True:
        for m in pb.get_ready_matches(bracket):
            bracket = pb.report_result(bracket, m.id, decide(bracket, m))
        if pb.is_complete(bracket):
            break
        bracket = pb.advance_swiss_round(bracket)

    pairs = [
        frozenset((m.participant1_id, m.participant2_id))
        for m in bracket.matches
        if m.participant1_id is not None and m.participant2_id is not None
    ]
    assert len(pairs) == len(set(pairs))


def test_state_draft_builds_without_locking() -> None:
    draft = pb.generate_swiss(make_participants(8), rounds=3, state=pb.BracketState.DRAFT)
    assert draft.state is pb.BracketState.DRAFT
    # Round 1 is still paired (Swiss can't be built otherwise), just not locked.
    assert len([m for m in draft.matches if m.round_number == 1]) > 0
    # Default remains PUBLISHED.
    assert pb.generate_swiss(make_participants(8), rounds=3).state is pb.BracketState.PUBLISHED


# --- Pairing when a rematch cannot be avoided --------------------------------------------


def test_fewest_rematches_beats_the_old_neighbour_fallback() -> None:
    # 1-4 have all met, so one of them must face another again; 5 and 6 absorb the other two.
    # Pairing neighbours blindly, as the old fallback did, gives (1,2), (3,4): two rematches.
    from pybracket.pairing import pair_fewest_rematches

    played = {frozenset(p) for p in [(1, 2), (1, 3), (1, 4), (2, 3), (2, 4), (3, 4)]}
    pairs = pair_fewest_rematches([1, 2, 3, 4, 5, 6], played)
    assert sorted(x for pair in pairs for x in pair) == [1, 2, 3, 4, 5, 6]
    assert sum(frozenset(p) in played for p in pairs) == 1


def _fewest(n: int, played: set[frozenset[int]]) -> int:
    """The true minimum number of rematches, by trying every pairing."""
    from functools import cache

    @cache
    def best(left: frozenset[int]) -> int:
        if not left:
            return 0
        x = min(left)
        return min(
            (frozenset((x, y)) in played) + best(left - {x, y}) for y in left if y != x
        )

    return best(frozenset(range(n)))


def test_pairing_always_finds_the_fewest_rematches() -> None:
    import random

    from pybracket.pairing import pair_fewest_rematches

    rng = random.Random(1)
    for _ in range(150):
        n = rng.choice((4, 6, 8, 10))
        density = rng.uniform(0.3, 1.0)
        played = {frozenset((a, b)) for a in range(n) for b in range(a) if rng.random() < density}
        pairs = pair_fewest_rematches(list(range(n)), played)
        assert sorted(x for pair in pairs for x in pair) == list(range(n))
        assert sum(frozenset(p) in played for p in pairs) == _fewest(n, played)


def test_a_dense_history_finds_the_round_without_rematches() -> None:
    # 48 players who have met 90% of the field, with one rematch-free round left open. The old
    # backtracking search ran out of budget here after 0.8 s and scheduled two rematches.
    import random

    from pybracket.pairing import pair_fewest_rematches

    for seed in range(4):
        rng = random.Random(seed)
        ids = list(range(48))
        hidden = ids[:]
        rng.shuffle(hidden)
        open_round = {frozenset(hidden[i : i + 2]) for i in range(0, 48, 2)}
        played = {
            frozenset((a, b)) for a in ids for b in range(a) if rng.random() < 0.9
        } - open_round
        pairs = pair_fewest_rematches(ids, played)
        assert sorted(x for pair in pairs for x in pair) == ids
        assert not any(frozenset(p) in played for p in pairs)


def test_a_forced_rematch_is_named_in_the_rounds_history() -> None:
    # Four players, four rounds: by round 4 everyone has met everyone, so the round must repeat
    # pairings. It still pairs, and the history says which pairings are rematches.
    b = pb.generate_swiss(make_participants(4), rounds=4)
    for _ in range(3):
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, m.participant1_id)
        b = pb.advance_swiss_round(b)
    event = b.events[-1]
    assert event.op == "advance_swiss_round"
    assert len(event.data["rematches"]) == 2


def test_a_round_without_rematches_names_none() -> None:
    b = pb.generate_swiss(make_participants(8), rounds=3)
    for m in pb.get_ready_matches(b):
        b = pb.report_result(b, m.id, m.participant1_id)
    b = pb.advance_swiss_round(b)
    assert "rematches" not in b.events[-1].data
