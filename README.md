# pybracket

A storage-agnostic, game-agnostic Python library for tournament bracket management.

Supports **single elimination**, **double elimination**, **round robin**, **Swiss**,
**gauntlet**, and **league** formats; chains them into **multi-stage tournaments** (pools →
bracket, season → playoffs); and layers in a library-wide scoring system — **best-of series**,
**points & draws**, and a **caller-owned tiebreaker chain**.

- **Storage-agnostic.** The library never touches a database. Every operation takes and
  returns plain Python dataclasses; the caller owns persistence.
- **Game-agnostic — the library names no stat.** You supply stat names (per game or match),
  choose aggregations (for / against / diff / count / avg) and tiebreaker priority order; the
  library does the arithmetic. Static ratings still flow through `Participant.stats`.
- **Immutable-ish.** `report_result()`, `unwind_result()`, and the round-advancing helpers
  return a *new* `Bracket` rather than mutating in place, so callers can diff before/after.
- **No runtime dependencies.** The core has zero third-party runtime dependencies.

## Installation

```bash
pip install -e ".[dev]"   # editable install with test/lint tooling
```

Requires Python 3.10+.

## Quickstart

```python
import pybracket as pb

players = pb.players(["Peach", "Mario", "Yoshi", "Daisy"])   # best seed first
bracket = pb.generate_single_elim(players)

match = pb.get_ready_matches(bracket)[0]                      # Peach vs Daisy
bracket = pb.report_result(bracket, match.id, match.participant1_id)
print(bracket)
```

```text
single elim · 4 players · published · 1 played

Semifinals  Final
Peach ┐
      ├─#1  Peach ┐
Daisy ┘           │
                  ├─#3
Mario ┐           │
      ├─#2  ──────┘
Yoshi ┘

Ready: #2 Mario vs Yoshi
```

Report results until `pb.is_complete(bracket)`, or let `play_out` finish the event:

```python
bracket = pb.play_out(bracket)               # the better seed always wins; or pass pick(a, b)
print(pb.get_winner(bracket).name)
for placement in pb.get_placements(bracket):
    print(placement.position_label, placement.participant_id)
```

`play_out` is quick enough to simulate with: [examples/win_odds.py](examples/win_odds.py) plays
thousands of brackets to estimate each player's chances, and
[examples/pools_to_bracket.py](examples/pools_to_bracket.py) runs pools into a playoff.

In an application, build `pb.Participant(id=..., seed=..., name=...)` with your own ids instead of
`pb.players`, and store what `pb.bracket_to_dict` gives you.

## The API at a glance

Every function takes a bracket and returns a new one. The old one is never changed.

| To | Use |
|---|---|
| Start an event | `generate_single_elim`, `generate_double_elim`, `generate_round_robin`, `generate_swiss`, `generate_gauntlet`, `generate_league`, or `generate("swiss", players, rounds=5)` when the format is data |
| See it | `print(bracket)`, `render`, `get_ready_matches`, `get_standings`, `get_placements`, `get_winner`, `is_complete` |
| Play it | `report_result`, `report_results` (a batch), `report_game` (one game of a series), `report_draw`, `report_double_forfeit`, `report_choice` (gauntlet), `advance_swiss_round`, `play_out` |
| Fix it | `edit_result`, `edit_game` (one game of a series), `unwind_result`, `unwind_game`, `edit_swiss_result` |
| End it early | `end_series`, `end_bracket`, `end_phase`, `end_tournament`, and `resume_*` to undo |
| Change the field before play | `with_participants`, `reseed`, `publish_bracket` |
| Settle a tie | `cutoff_ties`, `play_tiebreak`, `break_tie`, `set_phase_tiebreakers` |
| Change the field during play | `add_participant`, `enter_participant`, `withdraw`, `reinstate`, `substitute`, `rename_participant` |
| Set the rules | `set_best_of`, `PointsSystem`, `adjust_points`, the `...Tiebreaker` classes, the league `with_*` functions |
| Chain formats | `generate_tournament`, `PhaseSpec`, `Qualification`, `advance_phase`, `fill_phase` (pool by pool), `tournament_placements` |
| Store it | `bracket_to_json`, `bracket_from_json`, `check_invariants`, `bracket_changes`, `match_rows` |

Anywhere an option is an enum, its string value works too: `pairing_method="monrad"`,
`withdraw(b, 4, "forfeit_remaining")`.

### Swiss

```python
bracket = pb.generate_swiss(players, pairing_method=pb.PairingMethod.DUTCH)
# Play round 1...
# then generate the next round's pairings:
bracket = pb.advance_swiss_round(bracket)
```

A bye scores as a win (FIDE's full-point bye; MTG scores it 2-0): the recipient pairs and
ranks as a 1-0 player, with no opponent recorded, so Buchholz never sees it.

The knobs, all serializable and all valid as `PhaseSpec` config keys:

```python
sw = pb.generate_swiss(players,
    points=pb.PointsSystem(win=1, draw=0.5, loss=0),        # chess scoring; enables draws
    pairing_method=pb.PairingMethod.BUCHHOLZ,               # CS2-Major: fold score groups
    accelerated_rounds=2)                                    # FIDE acceleration, rounds 1-2

# hardest-schedule-vs-easiest within each score group, seed split in round 1
# top half of the seeding carries a virtual win in pairing scores (never in standings)

# A latecomer can join a started event (FIDE late entry): the next advance_swiss_round
# pairs them, and the rounds they missed score zero — or award them a half point per
# missed round (the common TO courtesy) with bye_credit=.
sw = pb.add_participant(sw, pb.Participant(id=99, name="Late Larry", seed=17),
                        bye_credit=pb.ByeCredit.DRAW)

# Requested byes (chess-style): a player sits a round out for credit the TO chooses —
# WIN (full point), DRAW (the half-point bye), ZERO (recorded absence). Everyone else
# pairs normally.
sw = pb.advance_swiss_round(sw, byes={4: pb.ByeCredit.DRAW})

# Manual pairings: the escape hatch for pairing rules the library doesn't model (club
# avoidance, protected pairings, an external FIDE engine). Compute them however you like
# and hand them in as data; validation still guards coverage and rematches.
sw = pb.advance_swiss_round(sw, pairings=my_pairing_fn(sw), byes={9: pb.ByeCredit.ZERO})
```

For MTG events, rank by the MTR Appendix C chain instead of Buchholz — averages with 0.33
floors, which diverge from Buchholz sums as soon as drops make match counts unequal:

```python
sw = pb.generate_swiss(players, tiebreakers=[
    pb.WinCountTiebreaker(),
    pb.OpponentMatchWinPercentage(),   # OMW%
    pb.GameWinPercentage(),            # GW%  (needs report_game per-game results)
    pb.OpponentGameWinPercentage(),    # OGW%
])
```

### Best-of series, points & tiebreakers

Track each game of a best-of-N match (not just the series winner), award points with draws,
and rank by a tiebreaker chain you control. This layer is library-wide — any format can use it.

```python
# Report game-by-game; the match resolves at the clinch (best_of // 2 + 1) and advances.
bracket = pb.set_best_of(bracket, 3)
bracket = pb.report_game(bracket, match_id, winner_id, stats={"runs": (7, 3)})
pb.get_match(bracket, match_id).series_score   # -> (games_p1, games_p2)

# A Series says more than a number: play every game (a fixed-length series), and what each
# game is planned to be (opaque labels: the ruleset each game of a three-mode best-of-3 uses).
bracket = pb.set_best_of(bracket, pb.Series(3, games=("stars_off", "stars_on", "big_balla")))
night = pb.set_best_of(two_teams, pb.Series(9, play_all=True))   # all nine games count
m = pb.get_match(bracket, match_id)
m.modes_left                                      # -> ["stars_off", "stars_on", "big_balla"]
# Played in another order? Say which one it was, and it is marked off.
bracket = pb.report_game(bracket, match_id, winner_id, mode="stars_on")

# Best-of by stage: (side, round), a negative round counting from that side's end.
de = pb.set_best_of(de, 1, side_overrides={
    (pb.BracketSide.WINNERS, -1): 3,               # winners final
    (pb.BracketSide.GRAND_FINAL, 1): 5,            # grand final
})

# Standings formats can carry points + draws (league, swiss, and round robin all take points=):
rr = pb.generate_round_robin(players,
    points=pb.PointsSystem(win=3, draw=1, loss=0),
    times=2,                                     # every pair meets twice ("Round Robin 2x")
    tiebreakers=[
        pb.AccumulatedTiebreaker("runs", "diff"),   # run differential, then ...
        pb.HeadToHeadTiebreaker(),                   # ... results among whoever is still level
    ])
rr = pb.report_draw(rr, match_id)                # a no-winner result (standings only)

# Ranked by points (auto-primary when a PointsSystem is set), then your chain.
standings = pb.get_standings(rr)
standings[0].stat_totals["runs"]   # -> {"for": 45.0, "against": 30.0} — table columns, no chain change
```

The chain runs in the order you list it, each tiebreaker separating only players the ones before
left level. Listing head to head before run difference, the other way round from above, is a
different rule.

In a league, `RecordTiebreaker("division")` and `RecordTiebreaker("conference")` go by the share of
matches won inside each, and `AccumulatedTiebreaker("runs", within="division")` adds up only those.
`CommonOpponentsTiebreaker(minimum=4)` compares tied teams on the opponents they have all played.

**Points for how it was won.** Say it when you report the result, in your own words, and give the
label (or a series score) its own points as `(winner, loser)`:

```python
points = pb.PointsSystem(win=2, loss=0, decided_in={"extra innings": (2, 1)})  # a point for the loser
points = pb.PointsSystem(win=3, loss=0, scores={(2, 1): (2, 1)})               # 2-0 is worth 3-0
b = pb.report_result(b, 12, winner_id=4, decided_in="extra innings")
```

Every table counts the labels (`standing.decided_in["extra innings"]` is `(won, lost)`), with or
without points for them.

See [SCORING_DESIGN.md](SCORING_DESIGN.md).

### Team nights (Triple Play, two against two)

Enter the teams. A night is then one match between two of them, with a game for each pairing, and
a team tournament is an ordinary bracket of nights.

```python
pairings = [(a, b) for a in ("Mario", "Luigi", "Peach") for b in ("Bowser", "Wario", "Birdo")]
night = pb.generate_single_elim(pb.players(["Team A", "Team B"]))
night = pb.set_best_of(night, pb.Series(9, play_all=True, games=tuple(pairings)))
night = pb.report_game(night, 1, team_a, mode=("Mario", "Wario"), metadata={"game_id": 88})
pb.get_match(night, 1).modes_left        # -> the eight pairings still to play
```

Every pairing of two against two is four games, which can end level. Where draws aren't enabled,
one deciding game follows, between any pairing. Who is on a team, and each player's own record,
are yours to keep.

### Leagues (regular-season play)

A `league` is a season with a schedule. With no options everyone plays everyone once. The choices
are separate, so any of them go together:

```python
from pybracket import Calendar, Matchups, Pick

league = pb.generate_league(
    teams,
    divisions=2,
    matchups=Matchups(others=Pick(2, by="closest")),   # division once, plus 2 from the other
    calendar=Calendar(label="Week", off_rounds=[5], unavailable={7: [3]}),
    points=pb.PointsSystem(3, 1, 0),
)
print(pb.schedule_report(league))                      # check it before you post it

pb.league_schedule(league)         # rounds -> fixtures (home/away/division) for UIs
pb.division_standings(league, 0)   # one division's table; pb.get_standings(league) -> overall
```

**Who plays whom** (`Matchups`):

| You want | Write |
|---|---|
| Everyone home and away | `double=True`, or `Matchups(division=2)` in one division |
| 10 matches each, evenly strong opponents | `Matchups(matches=10)` |
| Division twice, everyone else once | `Matchups(division=2, others=1)` |
| Your equal in the other division and one above or below | `Matchups(others=Pick(2, by="closest"))` |
| Two opponents from each of 4 strength tiers | `Matchups(division=Pick(8, by="tiers", tiers=4))` |
| A random draw | `Matchups(division=Pick(6, by="random"), seed=3)` |
| Rivals always meet, some pairs never | `Matchups(matches=8, always=[(1, 2)], never=[(3, 4)])` |
| Two players meet exactly 4 times | `Matchups(exactly={(1, 2): 4})` |
| The whole season pair by pair | `Matchups(division=0, exactly={(1, 2): 5, (1, 3): 2, ...})` |
| Top tier 3 times each, bottom once, 2 matches between tiers | `Matchups(between={(0, 0): 3, (1, 1): 1, (0, 1): Pick(2)})` |
| Division twice, conference once, 2 from the other | `Matchups(division=2, conference=1, others=Pick(2))` |

Strength is the seed, so seed a season from the last one's table. If the numbers don't divide, one
team plays a match fewer, and where divisions are of different sizes a pair may meet twice.

**Tiers and conferences.** Divisions are equals unless you say `tiered=True`, which makes them
levels: the best seeds go in the first, and its last team counts as stronger than the second's best.
`conferences=2` groups divisions, and each conference then has its own tiers if the league is tiered.
`between` gives chosen divisions rules of their own, by number from 0.

```python
league = pb.generate_league(teams, divisions=2, tiered=True)            # top tier, bottom tier
league = pb.generate_league(teams, divisions=4, conferences=2)
pb.conference_standings(league, 0)                                      # one conference's table
```

**Tables** rank on wins (or points). When some play more matches than others, `rank_by="average"`
ranks on wins (or points) per match instead. Dock a team, or give it a bonus, with a reason the table
shows. The results stay, and 0 takes it back:

```python
league = pb.adjust_points(league, 7, -3, reason="No-shows in weeks 3 and 5")
```

**Series length** can go by who is meeting:

```python
league = pb.set_best_of(league, 3,
    matchup_overrides={"division": 5},     # or "conference", "others", or two division numbers
    pair_overrides={(1, 2): 7})            # rivals
```

**When** (`Calendar`). A round is whatever you play by: a week, a day, a slot on the night. `label`
names it. `rounds` sets the length (otherwise it is as short as possible), `per_round` allows more
than one match each, `off_rounds` are breaks, `unavailable` is when a team can't play, `fixed` puts a
match in a round, `rematch_gap` keeps return matches apart, and `interleague` says where matches
between divisions go. `open=True` has no rounds at all: play by a deadline.

**Home and away** is evened out over the season with no more than two in a row wherever possible.
`homes="split"` says each match has one game at each side's home, and `homes="none"` that it
doesn't matter.

A setup that can't be done is refused with the reason. `schedule_report` notes anything that came
out uneven.

**During the season**, results always stay:

```python
league = pb.postpone(league, match_id)                       # next round both are free, or a new one
league = pb.reschedule(league, from_round=6,                 # new rounds for what's left to play
                       calendar=Calendar(per_round=2))
league = pb.split_league(league, 2, from_round=12)           # top and bottom halves play on
teams, divisions = pb.next_season(league, move=2)            # final table, 2 up and 2 down
league = pb.generate_league(teams, divisions=divisions, tiered=True)
```

Divisions can be chosen rather than snake-dealt, and `intra_division=False` plays only across
them. This gives six individuals the nine games of a Triple Play night, with a table of players
and no winning side; to have a team win the night, enter teams instead (above).

```python
night = pb.generate_league(players,
    divisions=[[1, 4, 6], [2, 3, 5]],                    # the organizer's sides
    intra_division=False,                                # nobody plays their own side
    cross_division=pb.CrossDivision(pairing="round_robin"))
```

A late entrant (see [Latecomers](#latecomers)) joins a started league or round robin with `add_participant`: they get a
fixture against everyone they would have met, slotted into rounds nobody has played yet where
both are free, then into rounds added at the end. Nothing already scheduled moves.

```python
league = pb.add_participant(league, pb.Participant(id=99, seed=9, name="Expansion FC"),
                            division=1)   # default: the smallest division
```

Home and away live in match metadata, which the TO can edit freely. A
league is also a `Phase` format, so `season → playoffs` is just a `Tournament` whose second
phase pulls qualifiers via a `Qualification`. See [LEAGUES_DESIGN.md](LEAGUES_DESIGN.md).

To own the schedule outright, pass `fixtures` — a list of rounds, each a list of
`(home_id, away_id)`:

```python
league = pb.generate_league(teams, fixtures=[
    [(1, 2), (3, 4)],     # round 1
    [(4, 1), (3, 2)],     # round 2 — repeat pairings are fine
])
```

pybracket checks only that the schedule is playable (known ids, nobody twice in a round) and
otherwise plays it as given. This is the escape hatch for what the options don't cover, such as
venues, dates and travel. It replaces the generated schedule, so it can't be combined with
`matchups`, `double` or `cross_division`; `divisions` still applies and labels each fixture.

Mid-season, `with_fixtures` rewrites only the rest of the season. Every round before
`from_round` is frozen, results and all:

```python
league = pb.with_fixtures(league, [
    [(1, 3), (2, 4)],     # becomes round 13
    [(1, 4), (2, 3)],     # round 14
], from_round=13)
```

The other `with_*` transforms regenerate the whole season, so they only work before it starts.
An empty list ends the season early. It raises rather than discard a result at
`from_round` or later; unwind those first.

### Multi-stage tournaments (pools → bracket and beyond)

Chain phases of any formats under one `Tournament`. "Pools" is just a grouped round-robin
phase (`groups=N`); the bracket is the next phase, pulling qualifiers via a `Qualification`.

```python
t = pb.generate_tournament(players, phases=[
    pb.PhaseSpec("pools", "round_robin", groups=2),           # phase 0, built live
    pb.PhaseSpec("cut", "double_elim",
                 entrants=pb.Qualification(
                     sources=pb.top_of_each_group("pools", 2),  # top 2 of each pool
                     seeding="snake")),
])

# Play each pool with the normal report_result, putting the result back on the phase:
for i, bracket in enumerate(t.phases[0].brackets):
    t.phases[0].brackets[i] = play(bracket)

# Seed the survivors into a DRAFT bracket the organizer can review (and reorder),
# then lock it in for play:
t = pb.draft_phase(t, "cut")
t = pb.draft_phase(t, "cut", new_seed_order=[...])  # optional manual reseed
t = pb.publish_phase(t, "cut")
t = pb.advance_phase(t, "cut")                       # or do draft + publish in one step
```

The lifecycle in one sentence: phase 0 is born `PUBLISHED` — it is the field phase, there
is nothing upstream to review, and `draft_phase` on it raises — while every later phase
waits as an unbuilt `DRAFT` until its sources complete and one `advance_phase` call (or
`draft_phase` + `publish_phase`, if the organizer wants the review step) brings it live.

Format options ride in `config` under the same keys the `generate_*` builders take — e.g.
`pb.PhaseSpec("swiss", "swiss", config={"rounds": 5, "tiebreakers": [pb.BuchholzTiebreaker()]})`.
`tiebreakers` accepts the same objects as the standalone generators (or their serialized spec
dicts) and is honored when the phase's brackets are built and ranked. An option the format
doesn't have raises, naming the phase. One asymmetry: a league
phase's divisions are its `groups=` — they label one shared bracket rather than splitting it —
so write `pb.PhaseSpec("season", "league", groups=2)`, not `config={"divisions": 2}`.

Once every phase is done, `pb.tournament_placements(t)` gives one final standing for the whole
event: playoff finishers first in their bracket's order, then everyone who went out in pools,
tiered by their place in their pool ("Top 12" for the four third-placed players).

A published phase is never rebuilt in place: `revert_phase` it first, which discards its results.

`top_of_each_group("pools", 2)` takes each pool's top two and `top("pools", 4)` the best four
overall. For "every pool's top two and the two best thirds", add
`pb.best_of_place("pools", 3, 2)`. Players from different pools are compared on their place, then
their record per match (pools can differ in size), then their seed.

`wild_cards` takes the next best whatever place they came, and `conference` keeps to one conference.
An NFL-style bracket is four division winners and three wild cards, one bracket per conference:

```python
pb.PhaseSpec("east", "single_elim", entrants=pb.Qualification(
    pb.best_of_place("season", 1, 4, conference=0) + pb.wild_cards("season", 3, conference=0)))
```

**Reseeding after every round**, so the best team left always plays the worst one left, is a phase
per round, each feeding the next. `reseeded` writes them out: this makes `"east round 1"`,
`"east round 2"` and the final, `"east"`:

```python
phases = [season, *pb.reseeded("east", seven_seats, teams=7)]
```

**A split season** is two league phases feeding a final. `group_assignment="same"` keeps the
divisions, and plays the first half's matches again with the venues swapped. `spares` says who comes
in if one team wins both halves:

```python
pb.PhaseSpec("fall", "league", group_assignment="same", config=rules,
             entrants=pb.Qualification(pb.all_of("spring"))),
pb.PhaseSpec("final", "single_elim", entrants=pb.Qualification(
    [pb.place("spring", 1), pb.place("fall", 1)], spares=pb.places("spring+fall", 1, 8))),
```

`"spring+fall"` is one table over both halves, so those spares are the best record of the year. It
works wherever a phase is named as a source, in `break_tie`, and in
`pb.phase_standings(t, "spring+fall")`, which gives the rows. Both halves must be a league (or a
single round robin) with the same points.

`group_assignment` can also be the groups themselves, `[[1, 4, 5], [2, 3, 6]]`, for a league whose
divisions are already set or pools you draw yourself.

#### Keeping pool-mates apart

An elimination bracket is seeded by finish: every pool's winner, then every second place, and so
on. Pool-mates are then kept apart for as long as the bracket's shape allows, losers bracket
included, by trading seeds only between players who finished in the same place. So nobody gets a
worse draw than their finish earned, and they trade a bye only where pool-mates would otherwise
open against each other. The `draft_phase` event lists who moved, and from which seed, under
`kept_apart`. `seeding="rank"` turns this off, and `new_seed_order` sets the order by hand.

After a single Swiss, the same goes for players who met in it: they are kept apart by trading seeds
only between players with the same record. In simulated 24-player events with a top 8, that takes
the quarterfinals that repeat a Swiss match from about 1.4 of the 4 to fewer than 0.1.

#### Starting the bracket pool by pool

Pools rarely finish together. With `early=True` the bracket is laid out from the places it will be
made of, so anyone whose pool is done sees their match and can play it once their opponent is in:

```python
t = pb.advance_phase(t, "cut", early=True)   # open seats read "pools G1#2": pool 1, 2nd place
...                                          # a pool finishes
t = pb.fill_phase(t, "cut")                  # seat whoever has qualified since
```

Call `fill_phase` after any pool result: with nobody new it returns `t` itself. It never moves a
seat or touches a played match. With a fixed number through from each pool, the bracket ends up as
it would have if you had waited.

Places compared across pools, like a best third, wait for the last pool while everyone else plays
on. They are then shared out among the seats kept for them so that pool-mates stay apart. A place
with only one such seat has nobody to trade with, so that player can open against a pool-mate; wait
for the pools to finish if that matters more than starting early.

Once a pool's players are seated, a correction there that would change them is refused, while the
other pools carry on as normal.

#### Ties at the cut

When players nothing can separate are level and only some of them go through, `draft_phase` raises
`CutoffTieError` rather than quietly picking the better seed. (`fill_phase` leaves those seats open.)
`pb.cutoff_ties(t, "cut")` lists the ties, and you choose how to settle them:

```python
pool = t.phases[0].brackets[0]
t.phases[0].brackets[0] = pb.play_tiebreak(pool, [4, 5, 8])     # play it off, best_of=3 if you like
t = pb.break_tie(t, "pools", [5, 4, 8])                         # or enter a ruling, best first
t = pb.set_phase_tiebreakers(t, "pools", [                      # or rank on run difference
    pb.WinCountTiebreaker(), pb.HeadToHeadTiebreaker(), pb.AccumulatedTiebreaker("runs")])
t = pb.advance_phase(t, "cut", ties="seed")                     # or let the better seed through
```

Tiebreak matches are reported like any other but only order the players in them: records, points and
run totals stay as they were.

#### More chains

This generalizes to any chain — Swiss → top-cut, pools → pools → bracket, or the high/low
merge where one pool seeds everyone and another cuts to its top-N (`pb.all_of("pools#0") +
pb.top("pools#1", 4)`). See `MULTISTAGE_DESIGN.md`.

### Recipes the market runs

Setups real platforms run, expressed as compositions — each one is pinned as a test in
[tests/test_market_parity.py](tests/test_market_parity.py):

- **GSL groups** (Toornament "Bracket Groups"): `PhaseSpec("groups", "double_elim",
  groups=4, config={"survivors": 2})`, playoff entrants `top_of_each_group("groups", 2)`.
- **Amateur / redemption bracket** (start.gg needs a support ticket for this): two phases
  off one pool source — the pro bracket takes `top_of_each_group("pools", 2)`, the amateur
  bracket takes `[SlotRef("pools", k, EACH_GROUP) for k in (3, 4)]`.
- **Classification 5th–8th**: a second single-elim phase with
  `entrants=Qualification(sources=pb.places("main", 5, 8))`.
- **Double round-robin pools with a playoff**: one league phase — `PhaseSpec("season",
  "league", groups=4, config={"double": True})` — then `top_of_each_group("season", 2)`.
  (For a standalone table, `generate_round_robin(..., times=2)`.)

**CS-Major Swiss (3 wins through, 3 losses out)** is a loop, not a config: qualify or
eliminate by withdrawing at the threshold — `VOID_REMAINING` is forward-looking, so played
results stand and standings stay honest — and pair whoever is still competing:

```python
b = pb.generate_swiss(teams, rounds=5, pairing_method=pb.PairingMethod.BUCHHOLZ)
for round_number in range(1, 6):
    ...  # play the round's ready matches
    for s in pb.get_standings(b):
        if not pb.get_participant(b, s.participant_id).withdrawn and 3 in (s.wins, s.losses):
            b, _ = pb.withdraw(b, s.participant_id, pb.WithdrawalPolicy.VOID_REMAINING)
    if any(not p.withdrawn for p in b.participants):
        b = pb.advance_swiss_round(b)
```

Sixteen teams come out 8 qualified / 8 eliminated in 3–5 matches each, no rematches.

### Multi-round byes (single elimination)

```python
# Seeds 1-2 enter in round 3, seeds 3-4 enter in round 2, seeds 5-8 play round 1.
bracket = pb.generate_single_elim(players, bye_rounds={1: 2, 2: 2, 3: 1, 4: 1})

# Specify only the byes you care about — the engine fills in the rest. For a 16-team field,
# "the top four get a double bye" auto-completes with single byes for seeds 5-8.
bracket = pb.generate_single_elim(players_16, bye_rounds={1: 2, 2: 2, 3: 2, 4: 2})
bracket.config["bye_rounds_added"]  # -> {5: 1, 6: 1, 7: 1, 8: 1}

# Discover the bye configurations a field size supports (Big-12 style, etc.).
for option in pb.allowable_bye_options(14):
    print(option.rounds, option.label())  # e.g. "4×double, 6×single, 4 play in"
```

### Starting in the losers bracket, and other double elimination layouts

```python
# Sixteen qualifiers: seeds 1-8 start in winners, 9-16 in losers, one loss from going out. The best
# of the losers starters meet the weakest players who drop in, and the other way round.
bracket = pb.generate_double_elim(players, losers_start=8)

# Winners bracket losers drop in late-rematch order: no order puts the first possible rematch off
# for longer. drops="challonge" copies Challonge, which is as late up to 128 players but a little
# less fair, mostly when there are byes.
# To choose yourself, give one entry per round that drops into players already in losers: an
# ordering's name, or the winners matches numbered from the top.
bracket = pb.generate_double_elim(players_16, drops=[[4, 3, 2, 1], "natural"])
```

All of these work as a phase's `config` too, so pools can send their top two to the winners bracket
and the next two to losers: `top_of_each_group("pools", 4)` with `config={"losers_start": 8}`.
Any starting seating is a seed order, so `reseed` or `new_seed_order` covers a bracket somebody
arranged by hand. A bracket with a losers start can't take a latecomer once it is under way.

### The signup window

Generate in `DRAFT` while the field is still firming up, reshape as entrants arrive or scratch,
then lock it in. `with_participants` regenerates the bracket around the new list (every format;
seeds as you give them) and `reseed` reorders the field you have — both keep the history and both
work until the first result is reported.

```python
bracket = pb.generate_league(teams, state=pb.BracketState.DRAFT)
bracket = pb.with_participants(bracket, teams + [late_signup])   # one more signs up
bracket = pb.with_participants(bracket, [t for t in bracket.participants if t.id != 4])
bracket = pb.reseed(bracket, [3, 1, 2, 5])                       # final seeding
bracket = pb.publish_bracket(bracket)                            # locked; play begins
```

Signups themselves — who may enter, approvals, payment — are your application's; the library
takes the list you hand it. A manual-fixtures league is the one refusal: its schedule names
participant ids the library didn't choose, so regenerate it with
`generate_league(..., fixtures=...)`.

### History (the audit log)

Every bracket carries an append-only history — one event per operation call, starting with the
`generate_*` that created it.

```python
bracket = pb.report_result(bracket, match_id, winner_id,
                           audit=pb.Audit(by="matt", at="2026-07-16T14:03:00"))

for event in bracket.events:
    print(event.seq, event.op, event.target, event.audit.by)
```

Who, when, and why are **yours** — the library never fills them in. It has no clock on purpose: a
library that stamped `now()` could not record a season that already happened, so `at` is whatever
you pass (an ISO string, a unix int) and backfilling a 2019 season works like live play. `by` is
an opaque id the library carries and never interprets — there are no roles and no permissions.
The history serializes with the bracket, or apart from it (see "Storing brackets in a database").

A `Tournament` keeps its own log of phase-level acts, at a coarser grain — the tournament records
the decision, the phase's bracket records the work it took:

```python
t = pb.advance_phase(t, "cut", audit=pb.Audit(by="matt"))
[e.op for e in t.events]                        # -> [..., "draft_phase", "publish_phase"]
[e.op for e in t.phases[1].brackets[0].events]  # -> ["phase_build"]
```

See [AUDIT_LOG_DESIGN.md](AUDIT_LOG_DESIGN.md).

### Correcting a result

```python
# The winner was right and the score or the attached game was wrong: only this match changes.
bracket, _ = pb.edit_result(bracket, match_id, winner_id,
                            stats={"runs": (9, 2)}, metadata={"game_id": 88})

# The wrong winner: later results that depended on it are cleared, and come back as signals.
bracket, signals = pb.edit_result(bracket, match_id, right_winner_id)
for signal in signals:
    # Whatever you attached to the match (game ids, etc.), and any series games logged on it.
    release_game_records(signal.metadata, [g.metadata for g in signal.games])
```

To preview a correction, make the call and look at `signals` without keeping the bracket. For one
game of a series use `edit_game(bracket, match_id, game_number, winner_id)`, which likewise clears
later matches only if the series now goes to someone else or isn't over. `unwind_result` takes a
result out altogether. In a multi-stage event use `edit_phase_result`, which also refuses a
correction that would change who advanced into a phase already under way.

### Ending early

Not everything gets finished. Each of these keeps every result already in, and has an exact undo.

| It stopped | Call | Undo | What happens |
|---|---|---|---|
| A series, at 5-2 of nine | `end_series(b, match_id)` | `resume_series` | The leader wins the match and its games are kept. Pass `winner_id` to say otherwise. |
| A bracket | `end_bracket(b)` | `resume_bracket` | Unplayed matches are closed. A table is ranked as it stands; in an elimination everyone still in shares the top ("Top 3"), unless you pass `winner_id`. |
| Pools running late | `end_phase(t, "pools")` | `resume_phase` | The next phase can be drafted. |
| The whole event | `end_tournament(t)` | `resume_tournament` | Everyone gets a final placement, and phases that never started are skipped. |

Unless you choose forfeits below, nobody is credited for a match that wasn't played. A series under way when its bracket ends doesn't
count, so call `end_series` on it first if it should. After that, a score can still be corrected,
but to change who won, resume, make the change and end it again.

#### Pools that weren't played out

When a few players leave without finishing, everyone else has played a different number of matches.
No way of comparing them is fair to all, so you pick one with `settle`:

| `settle` | How the table is ranked | Who it can hurt |
|---|---|---|
| `"total"` (default) | On wins or points as they stand | Anyone whose opponent never turned up |
| `"average"` | On wins or points per match, then whoever played more | Anyone who played on and lost, against someone who stopped ahead |
| `"drop_no_shows"` | Results against a no-show count for nobody | Anyone who beat them |
| `"forfeit_no_shows"` | A no-show loses every match they left unplayed | Anyone who played them and lost |

```python
pool = t.phases[0].brackets[0]
pb.find_no_shows(pool)                   # -> ids of those who left most of their matches unplayed
pb.ending_options(pool)                  # -> the table under each rule; changes nothing

t = pb.end_phase(t, "pools", settle="drop_no_shows")   # no_shows=[...] to name them yourself
t = pb.advance_phase(t, "cut")                         # build the bracket and open it
```

Everything but `"total"` ranks no-shows below everyone else. They are whoever played less than half
as much of their schedule as the player who played the most, so a pool stopped early for everyone
singles nobody out. That can't tell whose fault it was, so pass `no_shows` when you know better.

A no-show can still reach the bracket if it takes everyone. To keep them out, withdraw them with
`withdraw_participant`. To put in someone who didn't qualify, list the whole field:
`advance_phase(t, "cut", [*ids, late_id])`. Best of all is to choose the rule before play starts.

### Latecomers

`add_participant(bracket, player)` puts somebody into an event that has started. In a round robin or
league they get a game against everyone they would have met, and in Swiss they join the next round.
In an elimination they take the empty side of a first-round bye, the lowest seed's unless you pass
`against`, for as long as nobody has played on from it. A gauntlet has no room.

In a tournament use `enter_participant(t, "pools", player)`, which puts them in the smallest pool and
lets them qualify from it. It also adds somebody directly to a later phase.

### Nobody turned up

`report_double_forfeit(bracket, match_id)` is for a match with neither player there. In a table it is
a loss for both. In an elimination both are out, and whoever they would have met next has a bye.

### Withdrawal

A competitor who stops competing part-way through — a team folding mid-season, a player dropping
out after round 3. What should happen to the matches they had left to play depends on your
competition's rulebook, so you pick; preview it first.

```python
impact = pb.withdrawal_impact(bracket, team, pb.WithdrawalPolicy.FORFEIT_REMAINING)
impact.unplayed             # -> match ids the policy would settle
impact.opponents_affected   # -> {opponent_id: free wins gained}
impact.standings_delta      # -> {id: (rank before, rank after)}, for a confirmation screen

bracket, signals = pb.withdraw(
    bracket, team, pb.WithdrawalPolicy.FORFEIT_REMAINING, audit=pb.Audit(by="matt")
)
```

`FORFEIT_REMAINING` concedes their remaining matches to each opponent; `VOID_REMAINING` marks
them never-needed and credits nobody, leaving a table with uneven games played (which is why
you'd choose it — `Standing.withdrawn` is there so you can render it). Either way the season can
finish, and results they already played always stand.

In an elimination somebody has to go through, so only `FORFEIT_REMAINING` is allowed. It also covers
matches they reach later: one waiting in the final, or due to drop into the losers bracket, forfeits
as soon as an opponent is known.

`EXPUNGE` is the third answer, and the one that reaches backwards: the entrant is struck from the
competition as if they had never entered, so they and **all** their matches leave the bracket —
including ones they played, which means the teams who beat them lose those wins. It is the EFL's
rule, applied to Bury FC in 2019. They vanish from the table rather than sitting in it on an empty
record, and every removed match comes back as a signal so you can scrub your own rows. Because
erasing a played result is only coherent where nothing advanced out of it, this is league and
round-robin only — Swiss and elimination raise and name what to use instead.

```python
impact = pb.withdrawal_impact(bracket, team, pb.WithdrawalPolicy.EXPUNGE)
impact.played               # -> match ids that would be erased; non-empty means others' records change
impact.opponents_affected   # -> {opponent_id: results taken back off them}

bracket, signals = pb.withdraw(bracket, team, pb.WithdrawalPolicy.EXPUNGE)
```

A forfeit is a win and a loss and **nothing else** — the library names no stat, and it has no
opinion on what a forfeit should score. If your competition awards a nominal scoreline, that is
your rulebook's convention and the numbers are yours; pairs are ordered `(withdrawn, opponent)`
and are re-ordered into each match's own slots, since a withdrawing team is home in some fixtures
and away in others:

```python
bracket, _ = pb.withdraw(bracket, team, policy, stats={"runs": (0, 9)})
```

In Swiss this is also what stops them being paired into every remaining round. Reversing it reads
the withdrawal back out of the bracket's history, so it puts back exactly what the policy did and
nothing else — it raises rather than clobbering a result you have corrected since. An `EXPUNGE`
comes back off a snapshot on the event, results and game logs intact, and that survives being
saved and reloaded, because reversibility that only worked in memory would not be reversibility:

```python
bracket, signals = pb.reinstate(bracket, team, audit=pb.Audit(by="matt"))
```

Reinstating into a **Swiss** event whose later rounds are already paired needs one more decision
from you, and refuses without it: those rounds were paired from standings that the returning
forfeit win moves, and from a field this player was not in. It is the same call, and the same
vocabulary, as `edit_swiss_result` — `KEEP` leaves them be and the player rejoins at the next
unpaired round; `REGENERATE_UNPLAYED` re-pairs the trailing rounds nobody has played yet, with
them back in; `REGENERATE` tears up every round after the withdrawal and hands back what it
destroyed as signals. (`SWAP` is refused: it trades two entrants' later paths when a result
changes hands, and reinstating un-plays the match rather than re-deciding it.)

```python
bracket, signals = pb.reinstate(bracket, player, swiss_policy=pb.SwissEditPolicy.REGENERATE_UNPLAYED)
```

### Substitution

When someone drops *and somebody else steps in* — a late signup taking over a leaver's slot —
`substitute` hands the departing player's remaining schedule to the newcomer. The identities stay
separate: every result the leaver played keeps their name, the newcomer starts 0–0 and accumulates
only from the matches they take over, and both appear in standings and placements with their
records split at the handoff (the leaver's row carries `Standing.withdrawn` so you can render the
departure). Works in every format; in Swiss the newcomer is simply paired from standings like any
late arrival, entering at zero.

```python
bracket, signals = pb.substitute(
    bracket, leaver, pb.Participant(id=99, seed=17, name="Late Signup"), audit=pb.Audit(by="matt")
)
```

A substitution is not a withdrawal — no matches were settled by a policy, so there is nothing for
`reinstate` to undo. To bring a substituted-out player back, substitute in the other direction:
pass their existing (withdrawn) `Participant` as the replacement and they are reactivated, resuming
their old row. A series the leaver was mid-way through is voided game by game so the newcomer
starts it fresh, with a signal per voided series exactly as `withdraw` gives you.

The other rulebook — the stand-in **inherits the record** — is the continuity convention, and it
works the opposite way: don't substitute. A participant id names an *entry* in the competition,
not a person, so the new player simply takes over the entry's remaining matches and its run at the
standings stays live — the right choice when a fresh 0–0 record late in a season could never
contend. `rename_participant` is the audited bookkeeping of that handoff: the display name follows
the new player and one event lands in the history, with who came in and why riding in the note.

```python
bracket = pb.rename_participant(
    bracket, entry, "Bobby (for Alice)", audit=pb.Audit(by="matt", note={"reason": "handoff"})
)
```

Which convention applies is your rulebook's call, per event — the library implements both and
defaults to neither.

In a multi-stage tournament, withdraw from the tournament instead: it applies the policy to the
phase in flight and marks the entry, so the departing team no longer qualifies out of it.

```python
t, signals = pb.withdraw_participant(t, team, pb.WithdrawalPolicy.VOID_REMAINING)
t = pb.draft_phase(t, "playoffs")   # the next finisher is promoted into the vacated slot
```

Backfill is skip-and-promote, and it lands in a `DRAFT` — a proposal you review, not a fait
accompli. Override it with `draft_phase(t, "playoffs", new_seed_order=[...])` as usual. If the
withdrawal would invalidate a phase that is *already* live, it raises and names the phases to
`revert_phase` first, rather than rebuilding a bracket out from under people; preview that with
`pb.withdrawal_changes_advancement(t, team)`.

### Serialization

```python
data = pb.bracket_to_dict(bracket)
same = pb.bracket_from_dict(data)        # round-trips with no data loss
text = pb.bracket_to_json(bracket)
same = pb.bracket_from_json(text)
```

Before storing a bracket, `pb.check_invariants(bracket)` checks it is structurally sound —
slots, statuses, results, every winner reaching the next match and every occupant explained by
a feeder, nobody scheduled twice in a round, state, history, division rosters — and raises
`pb.InvariantError` listing each problem. It takes about 1 ms on a 511-match double
elimination, so run it on every write and keep the stored version if it fails.

Every payload carries a `schema_version` (`pb.SCHEMA_VERSION`). You own persistence, so you
inherit any change to this shape — the stamp is what lets you tell stored payloads apart. Loading
a payload written by a *newer* pybracket raises rather than misreading it; an unstamped payload is
read as v1. Numbers keep their type (a points value of `3` reloads as `3`, not `3.0`), so a
bracket re-saves to the same JSON it was loaded from. `tests/fixtures/v1/` holds a stored payload
per format that every later version must still load.

### Storing brackets in a database

Each write is: load the board, run one operation, check it, save what changed. Three tools keep
that cheap and exact.

**Keep the history in its own table.** The history grows with every result (a 20-team
home-and-away season's is over a quarter of the payload), and the board doesn't need it.
`bracket.seq` is the latest entry's number, and it is saved with the board, so the next operation
numbers its entry correctly with none of the history loaded. It also works as the row's version
for optimistic locking.

```python
board = pb.bracket_to_dict(bracket, include_events=False)   # no "events"; "seq" kept
bracket = pb.bracket_from_dict(board)                       # history not needed to play on
new = pb.report_result(bracket, match_id, winner_id)
new.events                                                  # just the entry this call made
rows = [pb.event_to_dict(e) for e in new.events]            # one row each in your event table
```

Only `reinstate` reads the history, and it needs the `withdraw` and `reinstate` entries: load
them with `pb.bracket_from_dict(board, events=rows)`. Without them it says so, rather than
claiming there is no withdrawal. A tournament works the same way:
`tournament_to_dict(t, include_events=False)`, then
`tournament_from_dict(d, events=..., phase_events={(phase_id, group): rows})`.

**Write only the rows that moved.** `pb.bracket_changes(old, new)` compares two versions: the
matches and participants added, removed and changed, whether the rounds or the board's state or
config changed, and the new history entries. It is right for every operation, including the ones
that rebuild the bracket, and takes about 0.3 ms on 511 matches. `pb.tournament_changes` does the
same per phase bracket, keyed by `(phase id, group)`.

```python
ch = pb.bracket_changes(old, new)
moved = None if ch.rounds_changed else ch.matches_added + ch.matches_changed  # None: every row
upsert_match_rows(pb.match_rows(new, moved))
delete_match_rows(ch.matches_removed)
push_to_spectators(ch.matches_touched)
```

`pb.match_rows` gives those rows as flat `MatchRow`s with stable columns: status, both players,
winner, series score, the modes left to play and where each side goes next. With them in a table,
"which open matches are these two players in, and in which mode?" is one query, with no bracket
loaded. It takes a whole tournament too, keyed by phase, group and match id.

**Load an event that was already played in one call.** `pb.report_results(bracket, results)` takes
a list of `pb.MatchResult(match_id, winner_id, ...)` and gives the same bracket and history as one
`report_result` per entry, but copies the board once: a 256-player double elimination replays in
about 3 ms instead of half a second. If any result is refused, none are applied.

**Map errors without reading their messages.** Every `pb.PybracketError` has a stable `code`
(`"match_not_found"`, `"bracket_state"`, ...), a `kind`, and `details` with the ids involved
where the raise site names them. `kind` is one of `not_found`, `conflict` (the bracket's current
state refuses the request: refresh and decide again), `invalid` or `internal` (a corrupt bracket,
from `check_invariants`). The library knows nothing of HTTP; map `kind` to a status in one place.
`error.to_dict()` is a response body as it stands. `ValidationError` is also a `ValueError`.

## Design

See [SPEC.md](SPEC.md) for the full specification and [CONTRIBUTING.md](CONTRIBUTING.md)
for development workflow. Feature design docs:

- [SCORING_DESIGN.md](SCORING_DESIGN.md) — best-of series, stat accumulation, the tiebreaker
  chain, draws & points.
- [LEAGUES_DESIGN.md](LEAGUES_DESIGN.md) — the `league` format, divisions, cross-division play,
  schedule, and transforms.
- [MULTISTAGE_DESIGN.md](MULTISTAGE_DESIGN.md) — the Tournament/Phase engine and qualification
  wiring.

## Acknowledgements

pybracket is informed by and partially derived from
[brackets-manager.js](https://github.com/Drarig29/brackets-manager.js) by
[Corentin Girard (Drarig29)](https://github.com/Drarig29), released under the MIT License.
The double-elimination loser-drop placement and seed-ordering methods are ports of its
algorithms.

The Swiss pairing implementation follows the
[FIDE (Dutch) System, Handbook C.04.3](https://handbook.fide.com/chapter/C0403202602)
and the [FIDE General Handling Rules for Swiss Tournaments](https://handbook.fide.com/chapter/GeneralHandlingRulesForSwissTournaments202507).

Seeding theory draws on:

- *Optimal Seedings in Elimination Tournaments* — Moldovanu, Sela, et al.
- *Optimal Seedings Revisited* (Springer)
- *A Theory of Knockout Tournament Seedings* (Heidelberg)
- *Who Can Win a Single-Elimination Tournament?* (arXiv:1511.08416)
- *Competitive Intensity and Quality Maximizing Seedings* (Springer)
- *Tournament Design: A Review from an OR Perspective* (arXiv:2404.05034)

## License

MIT. See [LICENSE](LICENSE) — it carries both the pybracket and brackets-manager.js
copyright notices.
