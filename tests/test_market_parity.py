"""Market-parity pins: bracket setups real platforms run, expressed in pybracket.

Each test is a setup verified against how a real organizer/platform runs it — GSL groups
(Toornament Bracket Groups; an open issue in brackets-manager.js), start.gg-style amateur
brackets (start.gg needs a support ticket for these), CS-Major 3W/3L Swiss, classification
brackets, and Challonge-style pooled double round robins. They pin composition of existing
features, not any one format's internals.

Lifecycle note: phase 0 is born PUBLISHED (it is the field phase — never drafted); every
later phase gets `advance_phase` (= draft + publish) once its sources are complete.
"""
from __future__ import annotations

import pybracket as pb
from pybracket import (
    EACH_GROUP,
    MatchStatus,
    PairingMethod,
    PhaseSpec,
    Qualification,
    SlotRef,
    WithdrawalPolicy,
)

from tests.helpers import make_participants


def _play_phase(t: pb.Tournament, phase_id: str) -> pb.Tournament:
    """Report every ready match in every bracket of a phase until the phase completes."""
    ph = next(p for p in t.phases if p.id == phase_id)
    guard = 0
    while not pb.phase_is_complete(t, phase_id):
        progressed = False
        for bi in range(len(ph.brackets)):
            for m in pb.get_ready_matches(ph.brackets[bi]):
                ph.brackets[bi] = pb.report_result(ph.brackets[bi], m.id, m.participant1_id)
                progressed = True
        assert progressed, f"phase {phase_id!r} stalled with no ready matches"
        guard += 1
        assert guard < 400, f"phase {phase_id!r} did not terminate"
    return t


def test_gsl_groups_into_single_elim_playoff() -> None:
    """GSL/EVO: 16 -> four 4-player double-elim groups, two survive each -> top-8 playoff."""
    t = pb.generate_tournament(
        participants=make_participants(16),
        phases=[
            PhaseSpec(id="groups", format="double_elim", groups=4,
                      config={"survivors": 2, "grand_final_reset": False}),
            PhaseSpec(id="playoff", format="single_elim",
                      entrants=Qualification(sources=pb.top_of_each_group("groups", 2))),
        ],
    )
    t = _play_phase(t, "groups")
    group_results = pb.phase_results(t, "groups")
    assert len(group_results) == 16
    assert sum(1 for r in group_results if r.rank <= 2) == 8  # two per group qualify
    t = pb.advance_phase(t, "playoff")
    playoff = next(p for p in t.phases if p.id == "playoff")
    assert len(playoff.brackets[0].participants) == 8
    t = _play_phase(t, "playoff")
    assert pb.phase_results(t, "playoff")[0].rank == 1


def test_amateur_bracket_two_phases_off_one_source() -> None:
    """start.gg-style amateur/redemption bracket: four RR pools feed a pro bracket (top 2
    per pool) AND an amateur bracket (places 3-4 per pool) — two phases off one source.
    """
    t = pb.generate_tournament(
        participants=make_participants(16),
        phases=[
            PhaseSpec(id="pools", format="round_robin", groups=4),
            PhaseSpec(id="pro", format="single_elim",
                      entrants=Qualification(sources=pb.top_of_each_group("pools", 2))),
            PhaseSpec(id="amateur", format="single_elim",
                      entrants=Qualification(
                          sources=[SlotRef("pools", k, EACH_GROUP) for k in (3, 4)])),
        ],
    )
    t = _play_phase(t, "pools")
    for pid in ("pro", "amateur"):
        t = pb.advance_phase(t, pid, ties="seed")  # the top half always wins, so many tie
        t = _play_phase(t, pid)
    pro = {r.participant_id for r in pb.phase_results(t, "pro")}
    amateur = {r.participant_id for r in pb.phase_results(t, "amateur")}
    assert len(pro) == len(amateur) == 8
    assert not pro & amateur
    assert pro | amateur == {p.id for p in t.participants}


def test_cs_major_swiss_three_wins_through_three_losses_out() -> None:
    """CS-Major Swiss: 16 teams, qualify at 3 wins, eliminated at 3 losses. pybracket's
    recipe: withdraw(VOID_REMAINING) at either threshold — forward-looking only, so played
    results stand — then advance_swiss_round pairs whoever is still competing.
    """
    b = pb.generate_swiss(make_participants(16), rounds=5,
                          pairing_method=PairingMethod.DUTCH)
    qualified: list[int] = []
    eliminated: list[int] = []
    played_pairs: set[frozenset[int]] = set()
    for _ in range(5):
        for i, m in enumerate(sorted(pb.get_ready_matches(b), key=lambda m: m.id)):
            pair = frozenset((m.participant1_id, m.participant2_id))
            assert pair not in played_pairs, "a pairing was repeated"
            played_pairs.add(pair)
            winner = m.participant1_id if i % 2 == 0 else m.participant2_id
            b = pb.report_result(b, m.id, winner)
        for s in pb.get_standings(b):
            participant = next(p for p in b.participants if p.id == s.participant_id)
            if participant.withdrawn:
                continue
            if s.wins >= 3:
                b, _ = pb.withdraw(b, s.participant_id, WithdrawalPolicy.VOID_REMAINING)
                qualified.append(s.participant_id)
            elif s.losses >= 3:
                b, _ = pb.withdraw(b, s.participant_id, WithdrawalPolicy.VOID_REMAINING)
                eliminated.append(s.participant_id)
        if not any(not p.withdrawn for p in b.participants):
            break
        b = pb.advance_swiss_round(b)
    assert len(qualified) == 8
    assert len(eliminated) == 8
    played_counts: dict[int, int] = {}
    for m in b.matches:
        if m.status is MatchStatus.COMPLETED:
            for pid in (m.participant1_id, m.participant2_id):
                played_counts[pid] = played_counts.get(pid, 0) + 1
    assert min(played_counts.values()) >= 3
    assert max(played_counts.values()) <= 5


def test_classification_bracket_places_five_through_eight() -> None:
    """Olympic-style classification: SE-8 main event with a third-place match, then the QF
    losers (places 5-8) play their own bracket for final placement.
    """
    t = pb.generate_tournament(
        participants=make_participants(8),
        phases=[
            PhaseSpec(id="main", format="single_elim",
                      config={"third_place_match": True}),
            PhaseSpec(id="classif", format="single_elim",
                      entrants=Qualification(sources=pb.places("main", 5, 8))),
        ],
    )
    t = _play_phase(t, "main")
    main_results = pb.phase_results(t, "main")
    qf_losers = {r.participant_id for r in main_results if r.rank >= 5}
    t = pb.advance_phase(t, "classif")
    classif = next(p for p in t.phases if p.id == "classif")
    assert {p.id for p in classif.brackets[0].participants} == qf_losers
    t = _play_phase(t, "classif")
    assert pb.phase_results(t, "classif")[0].participant_id in qf_losers


def test_double_round_robin_pools_via_league_divisions() -> None:
    """Challonge 'Round Robin 2x' pools with a playoff, expressed as one league phase with
    four divisions and double=True: 16 teams -> 4x C(4,2) x 2 = 48 matches, then top two
    per division into an 8-team single elim.
    """
    t = pb.generate_tournament(
        participants=make_participants(16),
        phases=[
            PhaseSpec(id="season", format="league", groups=4,
                      config={"double": True, "points_system": pb.PointsSystem()}),
            PhaseSpec(id="playoff", format="single_elim",
                      entrants=Qualification(sources=pb.top_of_each_group("season", 2))),
        ],
    )
    season = next(p for p in t.phases if p.id == "season")
    assert len(season.brackets[0].matches) == 48
    t = _play_phase(t, "season")
    t = pb.advance_phase(t, "playoff", ties="seed")
    t = _play_phase(t, "playoff")
    assert pb.phase_results(t, "playoff")[0].rank == 1


def test_double_elim_edge_sizes() -> None:
    """3 players (smallest field where the losers bracket does anything) and 128 players
    (a full major) both build and play out.
    """
    for n in (3, 128):
        b = pb.generate_double_elim(make_participants(n))
        guard = 0
        while not pb.is_complete(b):
            for m in pb.get_ready_matches(b):
                b = pb.report_result(b, m.id, m.participant1_id)
            guard += 1
            assert guard < 300
        assert pb.get_winner(b) is not None
