"""How often does each player win? Play the same bracket thousands of times and count.

    python examples/win_odds.py
"""

import random
from collections import Counter

import pybracket as pb

RATINGS = {"Peach": 1720, "Bowser": 1655, "Mario": 1600, "Yoshi": 1580,
           "Daisy": 1540, "Wario": 1490, "Birdo": 1450, "Luigi": 1400}
RUNS = 2000


def coin_flip(a: pb.Participant, b: pb.Participant) -> pb.Participant:
    """The Elo odds of a beating b, decided by a weighted coin."""
    odds = 1 / (1 + 10 ** ((RATINGS[b.name] - RATINGS[a.name]) / 400))
    return a if random.random() < odds else b


field = pb.players(RATINGS)
for generate in (pb.generate_single_elim, pb.generate_double_elim, pb.generate_swiss):
    bracket = generate(field)
    wins = Counter(pb.get_winner(pb.play_out(bracket, coin_flip)).name for _ in range(RUNS))
    print(bracket.format.replace("_", " "))
    for name, n in wins.most_common():
        print(f"  {name:<8}{n / RUNS:6.1%}  {'█' * round(40 * n / RUNS)}")
