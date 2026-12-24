# Leagues — design

Status: **implemented** (2026-06-19). Target: league / regular-season play as a first-class
phase — round-robin at heart, but with **divisions**, **cross-division play**, an **optional
points system with draws**, **home/away (double) scheduling**, **best-of per match**, and a
TO-editable **schedule** — all expressed as composable transformations over a base league, and
plugging into the existing multi-stage `Tournament` (so a regular season feeds a playoff
bracket for free).

**Implementation status:** built in five slices — §A `league` format foundation
(`generate_league`, schedule-in-metadata, home/away, league-as-a-Phase), §B divisions (one
bracket with division labels; `division_standings`; multistage made division-aware), §C
home/away double round-robin, §D cross-division play (`CrossDivision`, four pairing strategies),
§E `with_*` transforms + `league_schedule` view. Divisions live as labels in **one** bracket
(not separate per-group brackets) so cross-division games can span them. Format presets are left
as thin recipes for examples/frontend (not blessed library types). Full suite green, mypy strict
+ ruff clean.

This builds on [MULTISTAGE_DESIGN.md](MULTISTAGE_DESIGN.md): a league is a **Phase format**, so
a single-phase `Tournament` *is* a standalone league, and `league → playoffs` is just a second
phase with a `Qualification`.

## 1. Motivation

Today round-robin is a single cycle scheduled by the circle method; "pools" is a grouped
round-robin phase. Neither models a real league season: no return fixtures (home/away), no
cross-division games, no points/draws, no editable round schedule. Leagues are the most
common "regular season" shape and the natural front half of `season → playoffs`.

The TO's mental model (from design Q&A): *set up divisions, then apply transformations* — make
it home-and-away, or best-of-3, decide how many cross-division games and how opponents are
chosen, and adjust the schedule (what plays when). The library should offer **sensible
auto-generated defaults plus a few named strategies**, and let the TO edit from there.

## 2. Decisions (from design Q&A)

1. **Scoring is win/loss by default, with an optional points layer** — and it, plus draws,
   per-game series, and tiebreakers, are **library-wide** (not league-specific), so they live in
   [SCORING_DESIGN.md](SCORING_DESIGN.md). The league just consumes them.
2. **A league is a Phase format.** A one-phase `Tournament` is a standalone league; multi-phase
   gives `season → playoffs`. No separate top-level league type.
3. **Cross-division play is auto-generated from a game count, with a pairing strategy** the TO
   picks: `balanced` (by seed), `random`, or `top_seed_favored`. (Plus "none" = isolated
   divisions = today's pools.)
4. **The schedule lives in match metadata**, not a heavy new object: round, home/away,
   date, venue, etc. The generator *writes* these; the TO edits them. The ranking engine never
   reads metadata (preserving the existing invariant) — see §6.
5. **`league` is its own format** (not sugar over `round_robin`). Confirmed: the config surface
   (divisions + cross-division + double + points) and the schedule don't fit the plain RR
   primitive, which stays simple.
6. **Tiebreakers are caller-owned over a generic accumulator** (the run-differential question):
   the library names no stat — the caller supplies names, aggregations, and priority order; the
   library provides arithmetic + built-in derived inputs. One handler, library-wide. Full design
   in [SCORING_DESIGN.md](SCORING_DESIGN.md).

## 3. Conceptual model

A league is a generalized round-robin phase:

```
Phase(format="league", groups=D, config={
    "double": False,                 # False = single RR, True = home/away double RR
    "best_of": 1,                    # per-match games (BO1/BO3/…); TO can override per round
    "points": None | PointsSystem,   # None = win/loss record; else points + draws
    "cross_division": CrossDivision | None,   # inter-division games (only meaningful if D>1)
})
```

Plus a `fixtures` argument to `generate_league` (not config — see §6) for a TO-supplied schedule:

```python
fixtures: list[list[tuple[Any, Any]]] | None   # None = generate; else rounds of (home, away)
```

- `groups=D` are the **divisions** (reuses the grouping mechanism: snake assignment, per-group
  standings, overall standings — all already in `phase_results`).
- With `D==1` it is a plain league table; with `D>1` it is divisions plus optional
  cross-division games.
- Output is **standings** (per division and overall), so a downstream `Qualification`
  (`top_of_each_group("season", 1)` for division winners, `top("season", 6)` for wildcards)
  feeds a playoff bracket exactly like Swiss→top-cut today.

### Why a new `league` format vs. extending `round_robin`

`round_robin` stays the simple primitive (one cycle, no points, no divisions-with-crossplay).
`league` is the composite that adds divisions+crossplay+double+points. They share the circle-
method scheduler and the standings engine; `league` is "round-robin with a richer config and a
schedule". (Alternatively `league` could be sugar that lowers to `round_robin`+config — decided
in §13.)

## 4. Scoring, series, draws & tiebreakers — see SCORING_DESIGN.md

The pieces a league needs that are **not league-specific** live in their own doc
([SCORING_DESIGN.md](SCORING_DESIGN.md)) because they apply library-wide (every format):

- **Per-game best-of series** — `Match.games` + `report_game`, so a BO3 records each game and
  its stats, not just the series winner. Library-wide (the user's "per game in a best-of, across
  the whole library").
- **Caller-defined stat accumulation** — a blessed `Match.stats` / `Game.stats` channel the
  engine sums and re-derives. The library names **no** stat: the caller owns the names
  (`"runs"`), the **aggregations** (`for`/`against`/`diff`/`count`/`avg`), and the **explicit
  priority order**; the library provides the arithmetic and built-in derived inputs (wins,
  games_won/lost).
- **Draws + optional `PointsSystem`** for standings.
- **The one tiebreaker chain** (`AccumulatedTiebreaker`, relational `HeadToHead` /
  `MiniLeague`), with a tournament-level default inherited by every phase.

## 5. League standings

A league ranks by the scoring layer above: by record (or `PointsSystem` points) then the
caller's tiebreaker chain. The **division** dimension is the only league-specific part, and it
reuses the existing grouping:

- `phase_results(t, "season", group=d)` → division *d*'s table; `group=None` → the overall
  table (for wildcards / cross-division seeding into playoffs).
- A configured `PointsSystem` + tiebreaker chain is set on the league phase (or inherited from
  the tournament default).

## 6. Scheduling

A season is three separate questions, each answered by one pure step in `pybracket/scheduling/`:

1. **Who plays whom** (`matchups.py`, from `Matchups`). Whole groups meet a set number of times.
   Where a team plays only some of a group, `Pick` says how they are chosen, and the choice is made
   for everyone at once: cheapest pairs first, then swaps that make the draw better. Everyone gets
   the number asked for, or one fewer for a single team where the total is odd.
2. **When** (`rounds.py`, from `Calendar`). Round robins go in their usual order, matches between
   divisions get rounds of their own, and anything left over is placed by moving others out of the
   way. The season is the shortest that works unless `rounds` sets it.
3. **Where** (`venues.py`). Each team's matches 1 and 2, 3 and 4, and so on are one home and one
   away. That is always possible, since the matches joined this way form lines and even loops, and
   it rules out three in a row. A return match always swaps hosts, which comes first and can bring
   runs of three back.

   Then `runs.py` goes after each run that is left. It first levels everyone's home and away totals,
   which can always be done, then turns round loops of matches (A hosts B, B hosts C, C hosts A), so
   that no total moves. Where no choice of hosts would do, matches trade rounds as well: everything
   linked to one match across two rounds changes places together, so nobody is ever double-booked.

**How good it is.** Measured against a SAT solver, which can prove that something is impossible.
Of 1,092 one-division seasons of 4 to 8 teams, given barely enough rounds, 294 were refused: the solver proved 280 of them
impossible, found none that could have been done, and ran out of time on 14. About 18,000 random
seasons of 4 to 12 teams with a match every round had no run of three between them, and nor do 56
shapes with 3 to 6 teams in each of 4 to 8 divisions. Under 2% of 2,000 seasons with conferences,
tiers and per-pair rules mixed at random kept one. The one real league tried that does is MLS's: two conferences of 15, everyone at home and away in them plus 6 others, leaves 4 teams of 30
with one. Most seasons take well under a tenth of a second, 40 teams about 0.2, and an 82-match season
for 30 teams about 5.

**Which rule applies** to a pair: `exactly`, then `between` for their two divisions, then `division`,
`conference` or `others`. A pair in `exactly` counts towards a `Pick` and towards `matches`.

**Tiers.** `tiered=True` says the divisions are levels, best first (within each conference, if there
are any). It changes three things: how teams are dealt, strength of opposition (`league_places`), and
the order of `next_season` and `tournament_placements`. Who plays whom is still up to `Matchups`.

**Uneven numbers of matches** are now easy to ask for, and a table of total wins then favours whoever
plays more. `rank_by="average"` ranks per match, and `schedule_report` suggests it when it matters.

**Playoff seats by conference** are ordinary slot references: `best_of_place(..., conference=0)` for
the division winners and `wild_cards(..., conference=0)` for the next best. See MULTISTAGE_DESIGN.md §3.

**Points taken away** (`adjust_points`) are kept in `config["adjustments"]`, one row per team, and are
added to what the table ranks on first. No match changes. Later Swiss pairings go by results, so they
don't move either.

**Series length by matchup** (`set_best_of(..., matchup_overrides=, pair_overrides=)`) uses the same
names as `Matchups`. Matches made later in the season, by a late entry, a split or `with_fixtures`,
follow it too.

**Records inside a division or conference** (`RecordTiebreaker`, or `within=` on an
`AccumulatedTiebreaker`) and **points for how a match was won** (`PointsSystem(scores=, decided_in=)`)
are in SCORING_DESIGN.md §5 and §6.

**Split seasons and reseeded playoffs** are phases, not league options: see MULTISTAGE_DESIGN.md §4.

**Known gaps:** one table over two half seasons (each phase keeps its own records), and a tiebreaker
on record against opponents the tied teams have in common.

The same participants, options and seed always give the same schedule, and only the shape of the
league matters, not who is in it.

**Musts and preferences.** `rounds`, `per_round`, `off_rounds`, `unavailable`, `fixed`, `always`,
`never` and `exactly` hold or the season is refused with the reason. `interleague`, `rematch_gap`, even opposition
and home balance are met as nearly as possible, and `schedule_report` notes what wasn't.

**The word for a round** is the organizer's (`Calendar.label`), because leagues play by the week, the
day or the slot. Names are `f"{label} {number}"`.

Each match's metadata carries `home_id`, `away_id` and `division`. The ranking engine never reads
them, so a TO may edit them. `league_schedule(bracket) -> list[ScheduledRound]` assembles the rounds
into a read model for UIs without storing a second copy.

`double`, `cross_division` and `intra_division` are shorthands that `_as_matchups` turns into the
same rules.

### Changing a season under way

`postpone` moves a match, `reschedule` gives what is left new rounds, and `split_league` replaces it
with groups cut from the table. All three (`league_changes.py`) keep results, and the first two keep
match ids. They reuse the steps above, starting from a later round, with the rounds already played
counted towards home and away. They set `config["rearranged"]`: the options still describe who plays
whom, which a late entrant needs, but no longer describe the board, so a rebuild reads the schedule
off the matches.

### TO-supplied schedules (`fixtures=`)

`generate_league(..., fixtures=[[(home, away), ...], ...])` replaces the generated schedule
outright: each inner list is a round. The library validates only that it is *playable* —
every id known, nobody hosting themselves, nobody twice in one round — and otherwise takes
it as given. Repeat pairings across weeks are legal (that is what a second leg is).

It is **incompatible with `double` / `cross_division`**, which exist to generate fixtures;
honouring one would mean silently overriding the other, so `generate_league` raises. `divisions`
still applies: it snake-seeds the rosters that drive per-division tables, and labels each
supplied fixture with its teams' division (`None` when they differ ⇒ a cross-division game).

This is deliberately the escape hatch for every scheduling constraint the library does not model
(see §13). It is an argument rather than config because the matches *are* the schedule — storing
the fixture list in config too would be a second copy that could drift from the board. Config
carries a `manual_schedule: True` flag instead; `_rebuild_league` reads it and recovers the
fixtures off the matches, so `with_best_of` / `with_points` preserve a TO's schedule rather than
silently reverting it to the circle method. `with_home_away` / `with_cross_division` *generate*
schedules and so refuse a manual league outright.

### Mid-season rebuilds (`with_fixtures`)

`with_fixtures(league, fixtures, from_round=N)` is the same escape hatch for a season already
underway. Rounds before `N` are frozen — results and all — and `N` onward is replaced by the
supplied fixtures, whose first round becomes `N`.

Every other transform is a whole-season regenerate, which is why `_rebuild_league` raises once any
result exists: they cannot express "keep what was played". This one splices instead, and so is the
only transform valid mid-season. It raises rather than discard a result at `N` or later — the
caller unwinds first if that is really what they want.

It is the primitive behind mid-season reshuffles generally, and after a **withdrawal** in
particular (see WITHDRAWAL_DESIGN.md): `reschedule` closes the gaps, and `with_fixtures` is for a TO who
wants to lay out the rest by hand.

Two details worth recording. The league becomes `manual_schedule: True`, and `double` /
`cross_division` are cleared — config must keep describing the board, and a later rebuild reading
a stale `double` would regenerate the wrong season. And new matches take **fresh ids**, never
recycled from the dropped tail, so a caller holding an old match id gets a lookup failure rather
than a different fixture wearing the same number.

Rounds are derived from the matches (`rounds_for`), so the two can't disagree about the season's
length.

## 7. Cross-division play

Only relevant when `groups (D) > 1`. The TO supplies how many inter-division games each team
plays and a strategy for choosing opponents:

```python
@dataclass(frozen=True)
class CrossDivision:
    games_per_team: int                 # inter-division games each team plays
    pairing: str = "balanced"           # 'balanced' | 'random' | 'top_seed_favored' | 'round_robin'
    repeat_home_away: bool = False      # if True, each cross pairing is played twice (H/A)
```

`pairing` strategies (how to choose each team's cross-division opponents when you can't play
everyone):

- **`balanced`** — opponents of *matching rank* across divisions (a team's nth seed plays other
  divisions' nth seeds), so strength of schedule is symmetric. The default.
- **`top_seed_favored`** — stronger teams get a marginally easier cross slate (or top seeds are
  steered apart), a deliberate competitive-balance lever.
- **`random`** — uniformly random legal opponents (seeded RNG for reproducibility).
- **`round_robin`** — if `games_per_team` allows, play *all* other-division teams (full
  interleague); the others are partial rotations.

Intra-division games are a full single/double RR within each division; cross games are added on top.
`CrossDivision` is kept for simple cases. `Matchups(others=...)` does the same and more (§6).

### Chosen divisions, and play only across them

`divisions=` is a count (snake-dealt) or the divisions themselves, as lists of ids, when the
organizer picks them: Triple Play's two sides, regions, teammates kept apart. Each list must name
every participant once; rosters are stored seed-ordered, and `config["explicit_divisions"]`
tells every rebuild (`reseed`, `with_participants`, the `with_*` transforms) to keep them rather
than re-deal. A rebuild with a new entrant refuses, since there is no division to put them in.

`intra_division=False` drops the games within each division. With
`CrossDivision(pairing="round_robin")` every member of one division plays every member of the
others and nobody plays their own side: six players in two sides of three play the nine
games of a Triple Play night in three rounds. It ranks the players; for a night a *team* wins,
enter two teams and play one nine-game series (see the README). It needs a `cross_division` (or `fixtures=`), since otherwise there
would be nothing to play.

### Late entry

`add_participant` enters a team into a started league (or round robin). They get a fixture
against everyone they would have met: their division (both legs in a double league), plus every
other division when interleague play is a full round robin. `division=` picks one; by default the
smallest. Games go into rounds nobody has played in yet where both teams are free, then into
rounds appended at the end; nothing already scheduled moves, so no result or match id
changes. A week settled only by a withdrawal's forfeits counts as unplayed, so a newcomer taking a
withdrawn team's place fills those weeks. A manual-schedule league refuses: add the games with
`with_fixtures`, where the TO decides where they land.

## 8. Transformations (the composable API)

The TO's "set up divisions, then apply home/away or BO3" maps to transforms that each return a
new bracket/phase (immutable-ish, like the rest of the library):

```python
league = generate_league(teams, divisions=4)          # base: 4-division single RR, win/loss
league = with_home_away(league)                        # -> double round-robin, venues assigned
league = with_best_of(league, 3)                       # BO3 every match (per-round override ok)
league = with_points(league, PointsSystem())           # W/D/L points + draws
league = with_cross_division(league, CrossDivision(games_per_team=2, pairing="balanced"))
```

Equivalently, all of it can be passed to `generate_league(...)`/`PhaseSpec(... config=…)` up
front; the `with_*` transforms are sugar that rebuild the schedule with the new option. Because
a league is a Phase, the same options are just `PhaseSpec("season", "league", groups=4,
config={…})` inside a `Tournament`.

Transforms operate **before play starts** (DRAFT/PUBLISHED with no results); applying one after
results exist raises, mirroring `reseed`'s state rules. (`set_best_of` already exists and is the
template for `with_best_of`.)

## 9. Suggested format presets

Thin recipes (frontend/`examples`, returning a plain league/Tournament — not blessed types,
per the pools→bracket decision):

| Preset | Shape |
| ------ | ----- |
| Soccer league | 1 division, `double=True`, `PointsSystem(3,1,0)`, BO1 |
| Group stage → knockout | `league` phase (D groups, single RR) → `single_elim`/`double_elim` via `top_of_each_group` |
| Conference season → playoffs | `league` D=2 with `CrossDivision`, then a seeded bracket pulling division winners + wildcards |
| Esports BO3 league | 1 division, single RR, `with_best_of(3)`, win/loss |

## 10. Integration with multi-stage

Nothing new: `league` produces standings, so it slots into a `Tournament` like any standings
format. `phase_results(t, "season", group=d)` gives a division table; `group=None` the overall
table; a downstream `Qualification` selects qualifiers. The multi-stage edit/unwind gate and the
draft/publish lifecycle apply unchanged.

## 11. Serialization

- `CrossDivision` is a flat dataclass stored in the phase/bracket `config` (extend
  `_config_to_dict`/`_from_dict`, like `PairingMethod` today).
- Schedule lives in `Round`s + match `metadata`, both already serialized.
- The scoring-layer additions (`Match.games`/`stats`, `PointsSystem`, tiebreaker chain,
  `AdvancementType.DRAW`) serialize per [SCORING_DESIGN.md](SCORING_DESIGN.md) §8.

## 12. Required engine changes (league-specific)

The scoring/series/tiebreaker engine work is in [SCORING_DESIGN.md](SCORING_DESIGN.md) §9.
League-specific on top of it:

- **`league` format + `generate_league` + schedule generator** (single/double RR, byes,
  home/away balancing) reusing `circle_method_rounds`.
- **Cross-division scheduler** (the four `pairing` strategies).
- **`league_schedule` view** and the `with_*` transforms.
- `get_placements` / `phase_results` already dispatch standings formats — add `"league"` to the
  standings set.

## 13. Open questions

Resolved: **`league` is its own format**; **home/away balancing** is in (see §6). Scoring/series/tiebreaker
questions (incl. per-game series, now *in*) are tracked in [SCORING_DESIGN.md](SCORING_DESIGN.md)
§10.

**Resolved 2026-07-16, reversed 2026-12-23: constraints on the schedule.** The first decision was to
leave every hard constraint to `fixtures=`, since each league has one more rule. In practice the
rules about *who meets and in which round* (rounds a team can't play, breaks, fixed matches, no three
in a row) decide whether a generated schedule is usable at all, so §6 now handles them. Venues, dates,
travel and broadcast windows are still the caller's, through `fixtures=`.

Still open (league-specific):

1. **Two-leg aggregate ties** (sum of home+away scores to decide a single winner) — a *bracket*
   concept, not a league. `set_best_of` gives a series decided by *games won*; an aggregate tie
   is decided by a *summed caller stat* across two legs, which is different arithmetic and fits
   the game-agnostic contract cleanly (the stat is the caller's). Currently unreachable; needs
   its own design.

## 14. Testing plan (league-specific)

Scoring/series/tiebreaker tests are in [SCORING_DESIGN.md](SCORING_DESIGN.md) §11. League-side:

- Single & double RR schedules: every pairing appears the right number of times; home/away
  balance; correct round count; odd-field byes.
- Cross-division: each strategy produces the right game counts and legal (inter-division)
  opponents; `balanced` is rank-symmetric; `random` is reproducible under a fixed seed.
- Transforms: `with_home_away` / `with_best_of` / `with_points` / `with_cross_division` rebuild
  correctly and raise once results exist.
- Integration: `league → playoffs` end-to-end; division winners + wildcards seeded into a
  bracket; serialization round-trip of a configured league.
