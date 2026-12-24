"""substitute(): hand a leaver's remaining schedule to a newcomer, identities kept separate.

The design rule under test throughout: substitution writes only to the board (re-pointed
unplayed slots, the withdrawn flag, one event) — the ranking engine learns nothing, so both
identities appear in standings/placements with their records split at the handoff.
"""
from __future__ import annotations

import pybracket as pb
import pytest

from tests.helpers import make_participants


def _sub(pid: int = 99, seed: int = 50) -> pb.Participant:
    return pb.Participant(id=pid, seed=seed, name=f"Sub {pid}")


def _play_one(b: pb.Bracket, pid: int) -> pb.Bracket:
    """Report one win for pid in their first ready match."""
    m = next(
        x
        for x in pb.get_ready_matches(b)
        if pid in (x.participant1_id, x.participant2_id)
    )
    opp = m.participant1_id if m.participant2_id == pid else m.participant2_id
    return pb.report_result(b, m.id, pid, stats={"runs": {pid: 4, opp: 1}})


# --------------------------------------------------------------------------------------
# The core promise: records split at the handoff, both on the leaderboard
# --------------------------------------------------------------------------------------


def test_league_handoff_splits_records_and_lists_both() -> None:
    lg = pb.generate_league(make_participants(6), double=True)
    lg = _play_one(lg, 4)
    lg, signals = pb.substitute(lg, 4, _sub())
    assert signals == []
    assert pb.get_participant(lg, 4).withdrawn
    assert not pb.get_participant(lg, 99).withdrawn

    for m in pb.get_ready_matches(lg):
        cur = pb.get_match(lg, m.id)
        lg = pb.report_result(lg, m.id, cur.participant1_id)
    assert pb.is_complete(lg)

    rows = {s.participant_id: s for s in pb.get_standings(lg)}
    assert 4 in rows and 99 in rows  # both identities on the table
    assert rows[4].wins == 1 and rows[4].losses == 0  # frozen at the handoff
    assert rows[4].wins + rows[4].losses + rows[99].wins + rows[99].losses == 10
    assert rows[4].stat_totals["runs"] == {"for": 4.0, "against": 1.0}


def test_schedule_read_model_shows_the_sub_going_forward() -> None:
    lg = pb.generate_league(make_participants(6), double=True)
    lg = _play_one(lg, 4)
    lg, _ = pb.substitute(lg, 4, _sub())
    fixtures = [f for w in pb.league_schedule(lg) for f in w.fixtures]
    naming_leaver = [f for f in fixtures if 4 in (f.home_id, f.away_id)]
    naming_sub = [f for f in fixtures if 99 in (f.home_id, f.away_id)]
    assert len(naming_leaver) == 1  # only the fixture they actually played
    assert len(naming_sub) == 9  # a 6-team double round robin: 10 per slot, 1 played


def test_sub_joins_the_leavers_division_and_both_stay_in_its_table() -> None:
    lg = pb.generate_league(make_participants(8), divisions=2, double=True)
    lg = _play_one(lg, 3)
    lg, _ = pb.substitute(lg, 3, _sub())
    d = 0 if 3 in lg.config["divisions"][0] else 1
    assert 3 in lg.config["divisions"][d] and 99 in lg.config["divisions"][d]
    ids = [s.participant_id for s in pb.division_standings(lg, d)]
    assert 3 in ids and 99 in ids


# --------------------------------------------------------------------------------------
# Formats beyond the league
# --------------------------------------------------------------------------------------


def test_swiss_frontier_repointed_then_sub_paired_from_standings() -> None:
    sw = pb.generate_swiss(make_participants(6), rounds=3)
    for m in pb.get_ready_matches(sw):
        sw = pb.report_result(sw, m.id, m.participant1_id)
    sw = pb.advance_swiss_round(sw)
    sw, _ = pb.substitute(sw, 2, _sub(77, seed=51))

    r2 = [m for m in sw.matches if m.round_number == 2]
    assert any(77 in (m.participant1_id, m.participant2_id) for m in r2)
    assert not any(
        2 in (m.participant1_id, m.participant2_id)
        for m in r2
        if m.status is pb.MatchStatus.READY
    )

    for m in pb.get_ready_matches(sw):
        sw = pb.report_result(sw, m.id, m.participant1_id)
    sw = pb.advance_swiss_round(sw)
    r3 = [m for m in sw.matches if m.round_number == 3]
    assert any(77 in (m.participant1_id, m.participant2_id) for m in r3)
    assert not any(2 in (m.participant1_id, m.participant2_id) for m in r3)

    for m in pb.get_ready_matches(sw):
        sw = pb.report_result(sw, m.id, m.participant1_id)
    rows = {s.participant_id: s for s in pb.get_standings(sw)}
    assert rows[2].wins == 1  # round-1 result stands, frozen
    assert 77 in rows


def test_elim_sub_takes_a_ready_slot_and_placements_list_both() -> None:
    se = pb.generate_single_elim(make_participants(8))
    for m in pb.get_ready_matches(se):
        se = pb.report_result(se, m.id, min(m.participant1_id, m.participant2_id))
    se, _ = pb.substitute(se, 1, _sub(50, seed=52))
    while not pb.is_complete(se):
        for m in pb.get_ready_matches(se):
            se = pb.report_result(se, m.id, m.participant1_id)
    pos = {p.participant_id: p for p in pb.get_placements(se)}
    assert pos[50].position == 1  # the sub won it all
    # The leaver places by the stage of their last contested match: they exited after the
    # quarterfinals, so they group with the quarterfinal losers.
    assert pos[1].eliminated_in == "Quarterfinals"


def test_elim_sub_into_a_pending_slot() -> None:
    se = pb.generate_single_elim(make_participants(8))
    qf = pb.get_ready_matches(se)[0]
    w = qf.participant1_id
    se = pb.report_result(se, qf.id, w)  # w occupies a PENDING semifinal slot
    se, _ = pb.substitute(se, w, _sub(60, seed=53))
    pend = next(
        m for m in se.matches if 60 in (m.participant1_id, m.participant2_id)
    )
    assert pend.status is pb.MatchStatus.PENDING
    while not pb.is_complete(se):
        for m in pb.get_ready_matches(se):
            se = pb.report_result(se, m.id, m.participant1_id)
    assert pb.is_complete(se)


def test_gauntlet_sub_completes() -> None:
    g = pb.generate_gauntlet(make_participants(4), style="single")
    m = pb.get_ready_matches(g)[0]
    g = pb.report_result(g, m.id, m.participant1_id)
    out = pb.get_ready_matches(g)[0].participant1_id
    g, _ = pb.substitute(g, out, _sub(70, seed=54))
    while not pb.is_complete(g):
        for m in pb.get_ready_matches(g):
            g = pb.report_result(g, m.id, m.participant1_id)
    assert pb.get_winner(g) is not None


# --------------------------------------------------------------------------------------
# Series, returning players, and the event log
# --------------------------------------------------------------------------------------


def test_mid_series_handoff_voids_partial_games_with_signal() -> None:
    lg = pb.generate_league(make_participants(4), best_of=3)
    m = next(x for x in lg.matches if 4 in (x.participant1_id, x.participant2_id))
    lg = pb.report_game(lg, m.id, 4)
    lg, signals = pb.substitute(lg, 4, _sub(9, seed=55))
    assert [(s.match_id, s.metadata) for s in signals] == [
        (m.id, {"substitution": "series_voided"})
    ]
    fresh = pb.get_match(lg, m.id)
    assert fresh.games == []  # the newcomer starts the series 0-0
    assert 9 in (fresh.participant1_id, fresh.participant2_id)


def test_returning_player_reactivates_instead_of_duplicating() -> None:
    lg = pb.generate_league(make_participants(4))
    lg = _play_one(lg, 4)
    lg, _ = pb.substitute(lg, 4, _sub(9, seed=56))
    lg, _ = pb.substitute(lg, 9, pb.get_participant(lg, 4))  # 4 comes back
    assert not pb.get_participant(lg, 4).withdrawn
    assert pb.get_participant(lg, 9).withdrawn
    assert sum(1 for p in lg.participants if p.id == 4) == 1
    assert lg.events[-1].data["reactivated"] is True
    for m in pb.get_ready_matches(lg):
        cur = pb.get_match(lg, m.id)
        lg = pb.report_result(lg, m.id, cur.participant1_id)
    assert pb.is_complete(lg)  # their record resumes accumulating on the same row


def test_one_event_with_the_handoff_data_and_lossless_roundtrip() -> None:
    lg = pb.generate_league(make_participants(6), double=True)
    lg = _play_one(lg, 4)
    before = len(lg.events)
    lg, _ = pb.substitute(
        lg, 4, _sub(), audit=pb.Audit(by="to-1", note={"reason": "dropped out"})
    )
    assert len(lg.events) == before + 1
    ev = lg.events[-1]
    assert ev.op == "substitute" and ev.target == 4
    assert ev.data["in"] == 99 and ev.data["reactivated"] is False
    assert len(ev.data["matches"]) == 9
    assert ev.audit is not None and ev.audit.by == "to-1"
    data = pb.bracket_to_dict(lg)
    assert pb.bracket_to_dict(pb.bracket_from_dict(data)) == data


def test_reinstate_refuses_a_substitution() -> None:
    # A substitution is not a withdrawal: no matches were settled by policy, so there is
    # nothing to restore — bringing the player back is another substitution.
    lg = pb.generate_league(make_participants(4))
    lg = _play_one(lg, 4)
    lg, _ = pb.substitute(lg, 4, _sub(9, seed=57))
    with pytest.raises(pb.BracketStateError, match="No withdrawal on record"):
        pb.reinstate(lg, 4)


# --------------------------------------------------------------------------------------
# Guards
# --------------------------------------------------------------------------------------


def test_guards() -> None:
    lg = pb.generate_league(make_participants(4))
    lg = _play_one(lg, 4)

    with pytest.raises(pb.ParticipantNotFoundError):
        pb.substitute(lg, 1234, _sub())
    with pytest.raises(pb.BracketStateError, match="already competing"):
        pb.substitute(lg, 1, pb.get_participant(lg, 2))
    with pytest.raises(pb.BracketStateError, match="Seed 2 is already taken"):
        pb.substitute(lg, 1, pb.Participant(id=5002, seed=2, name="X"))
    with pytest.raises(pb.ValidationError, match="empty name"):
        pb.substitute(lg, 1, pb.Participant(id=5003, seed=58, name=""))

    lg, _ = pb.substitute(lg, 4, _sub(9, seed=59))
    with pytest.raises(pb.BracketStateError, match="already withdrawn"):
        pb.substitute(lg, 4, _sub(10, seed=60))

    draft = pb.generate_league(make_participants(4), state=pb.BracketState.DRAFT)
    with pytest.raises(pb.BracketStateError, match="with_participants"):
        pb.substitute(draft, 1, _sub(11, seed=61))


# --------------------------------------------------------------------------------------
# The continuity convention: rename_participant. When the record belongs to the slot, the
# entry keeps playing under its id — the new player inherits the run at the standings —
# and the rename is the audited bookkeeping of the handoff.
# --------------------------------------------------------------------------------------


def test_record_continuity_new_player_inherits_the_run() -> None:
    # A strong player drops at the tail end; the incoming player takes over the ENTRY, so
    # the combined record stays live and can still win the league — the convention
    # substitute() deliberately does not implement.
    lg = pb.generate_league(make_participants(6), double=True)
    matches = [
        m for m in lg.matches if 2 in (m.participant1_id, m.participant2_id)
    ]
    for m in matches[:-1]:  # entry 2 wins everything up to its final fixture
        lg = pb.report_result(lg, m.id, 2)

    lg = pb.rename_participant(
        lg, 2, "Bobby (for Alice)", audit=pb.Audit(by="to-1", note={"reason": "handoff"})
    )
    ev = lg.events[-1]
    assert ev.op == "rename_participant" and ev.target == 2
    assert ev.data == {"from": "P2", "to": "Bobby (for Alice)"}

    for m in pb.get_ready_matches(lg):
        cur = pb.get_match(lg, m.id)
        winner = 2 if 2 in (cur.participant1_id, cur.participant2_id) else cur.participant1_id
        lg = pb.report_result(lg, m.id, winner)
    assert pb.is_complete(lg)
    top = pb.get_standings(lg)[0]
    assert top.participant_id == 2  # the entry's run survived the handoff
    assert pb.get_participant(lg, 2).name == "Bobby (for Alice)"

    data = pb.bracket_to_dict(lg)
    assert pb.bracket_to_dict(pb.bracket_from_dict(data)) == data


def test_rename_guards() -> None:
    lg = pb.generate_league(make_participants(4))
    with pytest.raises(pb.ValidationError, match="empty"):
        pb.rename_participant(lg, 1, "")
    with pytest.raises(pb.ParticipantNotFoundError):
        pb.rename_participant(lg, 1234, "Nobody")
