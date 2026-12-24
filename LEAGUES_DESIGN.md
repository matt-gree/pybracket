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
cross-division games, no points/draws, no editable matchweek schedule. Leagues are the most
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
4. **The schedule lives in match metadata**, not a heavy new object: matchweek, home/away,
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
fixtures: list[list[tuple[Any, Any]]] | None   # None = generate; else matchweeks of (home, away)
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

## 6. Scheduling (matchweeks via metadata)

The schedule is the existing `Round` list (one **matchweek** per round) plus per-match
metadata. The generator writes, the TO edits; the **ranking engine never reads metadata**.

Per-match metadata keys the generator writes:

```
{ "matchweek": 3, "home_id": 12, "away_id": 7, "date": None, "venue": None }
```

- **Single RR (`double=False`):** circle method as today; each pairing once. `home_id`/`away_id`
  alternate to balance home/away across the season.
- **Home/away (`double=True`):** every pairing twice with venues swapped; matchweeks are
  mirrored (week *k* and week *k+R*), the standard double-round-robin construction. Balanced so
  no team plays too many consecutive home/away (best-effort; §13 for hard constraints).
- **Odd team count:** a bye each matchweek (one team rests), recorded as a `BYE`/`NOT_NEEDED`
  match or a `metadata["bye_id"]` on the round — matching how round-robin handles odd fields.
- **Editing:** the TO reorders matchweeks or swaps a match's `matchweek`/`home_id`/`venue` in
  metadata; nothing in standings depends on it, so edits never invalidate results.

A `league_schedule(bracket) -> list[Matchweek]` view assembles the rounds+metadata into a
convenient read model (matchweek → list of fixtures) for UIs, without storing a second copy.

### TO-supplied schedules (`fixtures=`)

`generate_league(..., fixtures=[[(home, away), ...], ...])` replaces the generated schedule
outright: each inner list is a matchweek. The library validates only that it is *playable* —
every id known, nobody hosting themselves, nobody twice in one matchweek — and otherwise takes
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

`with_fixtures(league, fixtures, from_matchweek=N)` is the same escape hatch for a season already
underway. Matchweeks before `N` are frozen — results and all — and `N` onward is replaced by the
supplied fixtures, whose first week becomes `N`.

Every other transform is a whole-season regenerate, which is why `_rebuild_league` raises once any
result exists: they cannot express "keep what was played". This one splices instead, and so is the
only transform valid mid-season. It raises rather than discard a result at `N` or later — the
caller unwinds first if that is really what they want.

It is the primitive behind mid-season reshuffles generally, and after a **withdrawal** in
particular (see WITHDRAWAL_DESIGN.md): the remaining schedule is then unbalanced in ways only the
TO can adjudicate, so they solve it and hand in the tail. The library still does no constraint
solving.

Two details worth recording. The league becomes `manual_schedule: True`, and `double` /
`cross_division` are cleared — config must keep describing the board, and a later rebuild reading
a stale `double` would regenerate the wrong season. And new matches take **fresh ids**, never
recycled from the dropped tail, so a caller holding an old match id gets a lookup failure rather
than a different fixture wearing the same number.

Round names are derived from the matches (`_rounds_for`), because `matchweek_round_name` marks the
last week `(Final)` — a name that goes stale the moment the season changes length.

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

Intra-division games are a full single/double RR within each division; cross games are layered
on top into additional matchweeks. Total games per team =
`(division size − 1) × (1 or 2) + games_per_team × (1 or 2)`.

With two divisions, a `round_robin` cross pairing is scheduled by rotation (week `r` pairs the
`i`-th of the smaller division with the `(i + r)`-th of the larger), which takes exactly as many
matchweeks as the larger division has teams. More divisions use the greedy matchweek colouring.

### Chosen divisions, and play only across them

`divisions=` is a count (snake-dealt) or the divisions themselves, as lists of ids, when the
organizer picks them: Triple Play's two sides, regions, teammates kept apart. Each list must name
every participant once; rosters are stored seed-ordered, and `config["explicit_divisions"]`
tells every rebuild (`reseed`, `with_participants`, the `with_*` transforms) to keep them rather
than re-deal. A rebuild with a new entrant refuses, since there is no division to put them in.

`intra_division=False` drops the games within each division. With
`CrossDivision(pairing="round_robin")` every member of one division plays every member of the
others and nobody plays their own side: six players in two sides of three play the nine
games of a Triple Play night in three matchweeks. It ranks the players; for a night a *team* wins,
enter two teams and play one nine-game series (see the README). It needs a `cross_division` (or `fixtures=`), since otherwise there
would be nothing to play.

### Late entry

`add_participant` enters a team into a started league (or round robin). They get a fixture
against everyone they would have met: their division (both legs in a double league), plus every
other division when interleague play is a full round robin. `division=` picks one; by default the
smallest. Games go into matchweeks nobody has played in yet where both teams are free, then into
matchweeks appended at the end; nothing already scheduled moves, so no result or match id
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

Resolved: **`league` is its own format**; **home/away balancing** is in (v1 best-effort:
alternate venues, mirror the two halves; no hard constraint solver). Scoring/series/tiebreaker
questions (incl. per-game series, now *in*) are tracked in [SCORING_DESIGN.md](SCORING_DESIGN.md)
§10.

**Resolved 2026-07-16 — home/away hard constraints: won't do.** (No 3 consecutive home games,
derby spacing, venue availability, broadcast windows…) This is a constraint-satisfaction solver:
a different kind of software from the rest of the library, with an unbounded appetite for
constraints nobody can enumerate up front — every league has one more rule. Best-effort venue
balancing stays, and `fixtures=` (§6) is the answer for anything beyond it: run your own solver,
hand in the result. That keeps the hard part where the domain knowledge is, and it means the
library never has to adjudicate an infeasible constraint set.

Still open (league-specific):

1. **Two-leg aggregate ties** (sum of home+away scores to decide a single winner) — a *bracket*
   concept, not a league. `set_best_of` gives a series decided by *games won*; an aggregate tie
   is decided by a *summed caller stat* across two legs, which is different arithmetic and fits
   the game-agnostic contract cleanly (the stat is the caller's). Currently unreachable; needs
   its own design.

## 14. Testing plan (league-specific)

Scoring/series/tiebreaker tests are in [SCORING_DESIGN.md](SCORING_DESIGN.md) §11. League-side:

- Single & double RR schedules: every pairing appears the right number of times; home/away
  balance; correct matchweek count; odd-field byes.
- Cross-division: each strategy produces the right game counts and legal (inter-division)
  opponents; `balanced` is rank-symmetric; `random` is reproducible under a fixed seed.
- Transforms: `with_home_away` / `with_best_of` / `with_points` / `with_cross_division` rebuild
  correctly and raise once results exist.
- Integration: `league → playoffs` end-to-end; division winners + wildcards seeded into a
  bracket; serialization round-trip of a configured league.
