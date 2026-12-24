"""Two pools, then the top two of each into a double elimination.

    python examples/pools_to_bracket.py
"""

import pybracket as pb

names = ["Mario", "Luigi", "Peach", "Daisy", "Yoshi", "Birdo", "Wario", "Waluigi"]
tournament = pb.generate_tournament(pb.players(names), [
    pb.PhaseSpec("pools", "round_robin", groups=2),
    pb.PhaseSpec("playoffs", "double_elim",
                 entrants=pb.Qualification(pb.top_of_each_group("pools", 2))),
])

pools = tournament.phases[0]
pools.brackets = [pb.play_out(pool) for pool in pools.brackets]
tournament = pb.advance_phase(tournament, "playoffs")
print(tournament)

playoffs = tournament.phases[1]
playoffs.brackets = [pb.play_out(bracket) for bracket in playoffs.brackets]
by_id = {p.id: p.name for p in tournament.participants}
print("\nFinal standings")
for placement in pb.tournament_placements(tournament):
    print(f"  {placement.position_label}: {by_id[placement.participant_id]}")
