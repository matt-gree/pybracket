"""``generate`` and the format table: phases and rebuilds keep every option, and refuse unknown ones."""

from __future__ import annotations

from typing import Any

import pybracket as pb
import pytest
from pybracket import BracketSide, BracketState, PhaseSpec

from tests.helpers import make_participants

POINTS = pb.PointsSystem(win=3, draw=1, loss=0)
SPEC = POINTS.to_spec()

# (format, field size, options as code writes them, the same options as JSON carries them)
CASES: list[tuple[str, int, dict[str, Any], dict[str, Any]]] = [
    ("single_elim", 8, {"third_place_match": True}, {"third_place_match": True}),
    ("single_elim", 8, {"bye_rounds": {1: 2, 2: 2}}, {"bye_rounds": {"1": 2, "2": 2}}),
    ("single_elim", 8, {"survivors": 2}, {"survivors": 2}),
    ("single_elim", 8, {"protected_seeds": 4}, {"protected_seeds": 4}),
    ("double_elim", 8, {"grand_final_reset": False}, {"grand_final_reset": False}),
    ("double_elim", 8, {"bye_rounds": {1: 2, 2: 2}}, {"bye_rounds": {"1": 2, "2": 2}}),
    ("double_elim", 6, {"compact": False}, {"compact": False}),
    ("double_elim", 8, {"survivors": 4}, {"survivors": 4}),
    ("round_robin", 6, {"points": POINTS, "times": 2}, {"points": SPEC, "times": 2}),
    ("round_robin", 6, {"points": POINTS}, {"points_system": SPEC}),
    ("swiss", 8, {"rounds": 4, "pairing_method": pb.PairingMethod.MONRAD, "points": POINTS},
     {"rounds": 4, "pairing_method": "monrad", "points": SPEC}),
    ("swiss", 8, {"accelerated_rounds": 1}, {"accelerated_rounds": 1, "rounds": None}),
    ("swiss", 8, {"tiebreakers": [pb.MiniLeagueTiebreaker()]},
     {"tiebreakers": [{"type": "mini_league"}]}),
    ("gauntlet", 8, {"style": "dual", "opponent_choice": True},
     {"style": "dual", "opponent_choice": True}),
    ("league", 8, {"double": True, "best_of": 3, "points": POINTS},
     {"double": True, "best_of": 3, "points": SPEC}),
]


def _board(b: pb.Bracket) -> dict[str, Any]:
    d = pb.bracket_to_dict(b, include_events=False)
    del d["seq"]
    return d


@pytest.mark.parametrize(("fmt", "n", "options", "json_options"), CASES)
class TestEveryWayToBuildAgrees:
    def test_generate_matches_the_formats_own_generator(
        self, fmt: str, n: int, options: dict[str, Any], json_options: dict[str, Any]
    ) -> None:
        direct = getattr(pb, f"generate_{fmt}")(make_participants(n), **options)
        assert _board(pb.generate(fmt, make_participants(n), **options)) == _board(direct)
        assert _board(pb.generate(fmt, make_participants(n), **json_options)) == _board(direct)

    def test_a_phase_honours_the_same_options(
        self, fmt: str, n: int, options: dict[str, Any], json_options: dict[str, Any]
    ) -> None:
        direct = pb.generate(fmt, make_participants(n), **options)
        for config in (options, json_options):
            t = pb.generate_tournament(make_participants(n), [PhaseSpec("x", fmt, config=config)])
            assert _board(t.phases[0].brackets[0]) == _board(direct)
            again = pb.tournament_from_json(pb.tournament_to_json(t))
            assert pb.tournament_to_dict(again) == pb.tournament_to_dict(t)

    def test_reseeding_in_the_same_order_changes_nothing(
        self, fmt: str, n: int, options: dict[str, Any], json_options: dict[str, Any]
    ) -> None:
        b = pb.generate(fmt, make_participants(n), **options)
        assert _board(pb.reseed(b, list(range(1, n + 1)))) == _board(b)


@pytest.mark.parametrize("fmt", ["single_elim", "double_elim", "round_robin", "swiss", "league"])
def test_every_format_can_be_born_a_draft(fmt: str) -> None:
    b = pb.generate(fmt, make_participants(8), state="draft")
    assert b.state is BracketState.DRAFT
    grown = pb.with_participants(b, make_participants(10))
    assert grown.state is BracketState.DRAFT
    assert pb.get_ready_matches(pb.publish_bracket(grown))


class TestUnknownOptions:
    def test_a_typo_in_a_phase_names_the_phase_and_the_likely_option(self) -> None:
        with pytest.raises(pb.ValidationError, match="'swiss'.*'round'.*Did you mean 'rounds'"):
            pb.generate_tournament(
                make_participants(8), [PhaseSpec("swiss", "swiss", config={"round": 3})]
            )

    def test_another_formats_option(self) -> None:
        with pytest.raises(pb.ValidationError, match="Its options are"):
            pb.generate("round_robin", make_participants(4), third_place_match=True)

    def test_best_of_points_to_set_best_of(self) -> None:
        with pytest.raises(pb.ValidationError, match="set_best_of"):
            pb.generate("single_elim", make_participants(4), best_of=3)

    def test_unknown_format_lists_the_real_ones(self) -> None:
        with pytest.raises(pb.ValidationError, match="'single_elim'"):
            pb.generate("single", make_participants(4))

    def test_one_already_stored_does_not_stop_a_running_event(self) -> None:
        t = pb.generate_tournament(make_participants(4), [
            PhaseSpec("a", "round_robin"),
            PhaseSpec("b", "single_elim", entrants=pb.Qualification(pb.all_of("a"))),
        ])
        t.phases[1].config["from_an_older_version"] = 1
        t.phases[0].brackets[0] = pb.play_out(t.phases[0].brackets[0])
        assert pb.advance_phase(t, "b").phases[1].brackets


class TestRebuildKeepsSeries:
    def test_reseed(self) -> None:
        b = pb.set_best_of(
            pb.generate_double_elim(make_participants(8)), 3,
            side_overrides={(BracketSide.GRAND_FINAL, 1): 5, ("winners", -1): 7},
        )
        again = pb.reseed(b, [2, 1, 3, 4, 5, 6, 7, 8])
        assert [m.best_of for m in again.matches] == [m.best_of for m in b.matches]
        assert [r.best_of for r in again.rounds] == [r.best_of for r in b.rounds]
        assert again.config["series"] == b.config["series"]

    @pytest.mark.parametrize("n", [4, 16])
    def test_the_final_stays_the_final_when_the_field_changes_size(self, n: int) -> None:
        b = pb.set_best_of(
            pb.generate_single_elim(make_participants(8)), 1, side_overrides={("winners", -1): 5}
        )
        b = pb.with_participants(b, make_participants(n))
        last = max(m.round_number for m in b.matches)
        assert {m.best_of for m in b.matches if m.round_number == last} == {5}
        assert {m.best_of for m in b.matches if m.round_number != last} == {1}
        # and still does after another change, having been stored and loaded
        b = pb.with_participants(pb.bracket_from_json(pb.bracket_to_json(b)), make_participants(8))
        assert [m.best_of for m in b.matches if m.round_number == 3] == [5]

    def test_an_override_for_a_round_that_is_gone_is_dropped(self) -> None:
        b = pb.set_best_of(
            pb.generate_single_elim(make_participants(8)), 1, side_overrides={("winners", 3): 5}
        )
        b = pb.with_participants(b, make_participants(4))
        assert {m.best_of for m in b.matches} == {1}

    def test_with_best_of_replaces_it(self) -> None:
        league = pb.set_best_of(pb.generate_league(make_participants(4)), 3)
        assert {m.best_of for m in pb.with_best_of(league, 5).matches} == {5}


def test_byes_survive_a_dropped_entrant() -> None:
    """The byes asked for are kept, and the ones added to fit the old field size are worked out again."""
    for fmt in ("single_elim", "double_elim"):
        b = pb.generate(fmt, make_participants(8), bye_rounds={1: 2, 2: 2})
        field = [p for p in make_participants(8) if p.id != 5]
        smaller = pb.with_participants(b, field)
        fresh = pb.generate(fmt, field, bye_rounds={1: 2, 2: 2})
        assert _board(smaller) == _board(fresh)
        pb.check_invariants(smaller)


@pytest.mark.parametrize("scope", ["round", "semifinals"])
@pytest.mark.parametrize("n", [4, 6, 8, 9])
def test_publishing_a_gauntlet_phase_waits_for_the_choice(n: int, scope: str) -> None:
    config = {"style": "dual", "opponent_choice": True, "choice_scope": scope}
    t = pb.generate_tournament(make_participants(n), [
        PhaseSpec("a", "round_robin"),
        PhaseSpec("g", "gauntlet", entrants=pb.Qualification(pb.all_of("a")), config=config),
    ])
    t.phases[0].brackets[0] = pb.play_out(t.phases[0].brackets[0])
    published = pb.advance_phase(t, "g").phases[1].brackets[0]
    standalone = pb.generate_gauntlet(make_participants(n), **config)
    assert [m.status for m in published.matches] == [m.status for m in standalone.matches]


class TestStringsForEnums:
    """A value works wherever a member does, and a wrong one raises instead of being ignored."""

    def test_pairing_method(self) -> None:
        monrad = pb.generate_swiss(make_participants(8), pairing_method="monrad")
        assert (monrad.matches[0].participant1_id, monrad.matches[0].participant2_id) == (1, 2)
        with pytest.raises(pb.ValidationError, match="'nonsense' is not a PairingMethod.*'dutch'"):
            pb.generate_swiss(make_participants(8), pairing_method="nonsense")

    def test_policies_and_results(self) -> None:
        rr = pb.generate_round_robin(make_participants(4))
        for policy in pb.WithdrawalPolicy:
            by_value, _ = pb.withdraw(rr, 1, policy.value)
            assert by_value == pb.withdraw(rr, 1, policy)[0]
            assert pb.withdrawal_impact(rr, 1, policy.value) == pb.withdrawal_impact(rr, 1, policy)
        with pytest.raises(pb.ValidationError, match="forfeit_remaining"):
            pb.withdraw(rr, 1, "forfeit")
        m = rr.matches[0]
        done = pb.report_result(rr, m.id, m.participant1_id, "walkover")
        assert done.matches[0].advancement_type is pb.AdvancementType.WALKOVER

    def test_swiss_edits(self) -> None:
        b = pb.generate_swiss(make_participants(8))
        for m in pb.get_ready_matches(b):
            b = pb.report_result(b, m.id, m.participant1_id)
        b = pb.advance_swiss_round(b)
        for policy in pb.SwissEditPolicy:
            loser = b.matches[0].participant2_id
            assert (pb.edit_swiss_result(b, 1, loser, policy.value)
                    == pb.edit_swiss_result(b, 1, loser, policy))
