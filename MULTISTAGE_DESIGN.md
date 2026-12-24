# Multi-stage tournaments — design

Status: **spine implemented** (core `Tournament`/`Phase` engine + tests landed; see
"Implementation status" below). Target: a single umbrella that chains arbitrary
phases of different formats — pools→pools→bracket, pools→qualifier→final, Swiss→top-cut,
and the high-pool / low-pool merge from
[Slice 2024 "Stars Off"](https://www.start.gg/tournament/slice-2024/event/stars-off/).

### Implementation status

Landed (`pybracket/models/tournament.py`, `pybracket/tournament/`, serialization, tests in
`tests/test_tournament.py`, 16 cases):

- `SlotRef` / `Qualification` / `Phase` / `Tournament` / `PhaseSpec` / `Ranked` models, with
  the `ALL_PLACES` (place=0) and `EACH_GROUP` (group=-1) sentinels.
- `generate_tournament` (validates unique ids + acyclic earlier-only references; builds phase 0
  live, others empty/`DRAFT`).
- Lifecycle: `draft_phase` (with `new_seed_order` override), `preview_phase` (placeholders),
  `publish_phase`, `revert_phase`, `advance_phase`; plus `phase_results`, `phase_is_complete`,
  `is_phase_draftable`.
- Constructors `all_of` / `top` / `top_of_each_group` / `places` / `place` (spec string
  `"phase"` or `"phase#group"`).
- Merge seeding via the existing `qualifier_seed_order` (rank / snake / manual); same-source
  rematch repair applies only at a real merge (>1 source).
- `groups` works for **any** format (verified: `single_elim, groups=4` wave brackets).
- `tournament_to_dict/from_dict` + json round-trip.
- **`PoolsBracket` removed** (done): `formats/pools.py` deleted, `BracketFormat.POOLS` dropped,
  `tests/formats/test_pools.py` ported to the 2-phase `Tournament` shape, README + SPEC updated.
- **Truncation / early-stop** (done): single-elim and double-elim qualifier brackets via
  `survivors=N` (§16).
- **Phase config is honored and normalized** (done): `_build_one`/`_build_league` pass
  `tiebreakers` (all standings formats) and Swiss `pairing_method`/`allow_bye` through to the
  generators — previously they were silently dropped, so pools ranked (and qualified) by the
  *default* chain regardless of what the TO configured. `generate_tournament` normalizes
  `PhaseSpec.config` to spec form (live `Tiebreaker` objects → their `to_spec()` dicts, the same
  shape bracket configs store), which is also what makes a tournament with object-configured
  tiebreakers serializable. A league phase's divisions are its `groups=`; `config["divisions"]`
  raises rather than being ignored. `phase_is_complete(t, phase_id)` takes the tournament + id
  like every other phase function (was `(phase)`).
- **Advancement-aware unwind gate** (done): `edit_phase_result` / `unwind_phase_result` /
  `edit_changes_advancement` / `dependent_phases` (§11).
- **`state=` on `generate_swiss` / `generate_gauntlet`** (done): both now take
  `state: BracketState = PUBLISHED` and pass it to the `Bracket` constructor (threaded through
  the gauntlet build chain), so a downstream Swiss/gauntlet phase builds `DRAFT` directly
  instead of the old post-build `bracket.state` mutation in `_build_one` (§13).

The multi-stage feature is complete. Every spine/follow-up item above is implemented and
tested (687 tests; mypy strict + ruff clean; 98% line coverage on the new/changed modules,
the remainder being defensive guards).

## 1. Motivation

Today `PoolsBracket` ([formats/pools.py](pybracket/formats/pools.py)) is a *hardcoded
two-phase tournament*: `pools: list[Bracket]` (round robin) feeding `elimination: Bracket`,
with `config` describing the handoff. Its lifecycle —
`draft_pools_to_bracket` → `preview_pools_bracket` → `publish_bracket` — is exactly a
**phase-boundary lifecycle**: gather upstream results, build the downstream bracket in
`DRAFT`, let the TO review/reorder, then flip to `PUBLISHED`. The placeholder qualifier
`_placeholder("Pool A #1", origin_pool=…, origin_place=…)` is already an abstract
*reference to a not-yet-decided finisher*.

This proposal lifts those two hardcoded phases into an **ordered list of phases** and makes
the wiring between them a first-class object. It is an evolution of the existing pools
machinery, not a rewrite — `PoolsBracket` becomes one shape a `Tournament` can take.

### Goals

- Chain N phases of heterogeneous formats under one umbrella.
- Wire any phase's *output positions* into any later phase's *entrants* (supports
  many-to-one merges and one-to-many splits).
- Per-source advancement so "high pool seeds everyone, low pool cuts to top-4" is expressible
  — and it lives in the *downstream* `Qualification` (the consumer decides how many it pulls),
  not as a property of the upstream phase.
- Per-phase records stay independent. A tournament-total record is the **sum of phase records**
  via the query API; no result carries forward to change a later phase's outcomes.
- Reuse the draft / preview / publish lifecycle at every boundary.
- Preserve library principles: storage-agnostic, immutable-ish returns, library-recommends /
  TO-overrides, zero runtime deps.

### Non-goals (v1)

- **Carrying match records across a boundary** (Swiss points into a continued Swiss, "soft
  reset" top-cuts). v1 carries *seeding only*, matching today's pools. See §11.
- Mid-phase re-pairing that depends on another phase's live state.

## 2. Conceptual model

```
Tournament (umbrella)
  └── phases: [Phase, Phase, …]          ordered, topologically sorted
        each Phase:
          ├── format            round_robin | swiss | single_elim | double_elim | gauntlet
          ├── groups            1 (single bracket) or N parallel sub-brackets — ORTHOGONAL to
          │                     format: round_robin×N = pools, single_elim×N = wave/bracket-pools
          ├── entrants          None (phase 0, seeded from the tournament field) OR a Qualification
          ├── brackets          list[Bracket]   (1 for groups=1, N for grouped)
          └── state             DRAFT | PUBLISHED | COMPLETE
```

Phases are connected by **slot references**, not by participants. A phase exposes a ranked
output addressable as `(phase_id, group, place)`; a later phase names its entrants as a list
of those addresses. The reference resolves to a concrete participant only once the source
phase is `COMPLETE`.

This single indirection yields the whole DAG for free:

- **Linear chain** — phase *k*'s entrants reference phase *k-1*.
- **Many-to-one merge** — entrants pull from several sources (high pool + low pool → top cut).
- **One-to-one split** — a championship phase pulls places 1–4, a consolation phase pulls 5–8.

## 3. New primitive: the slot reference

```python
@dataclass(frozen=True)
class SlotRef:
    """A reference to a ranked finishing position of an upstream phase."""
    phase: str                  # source phase id
    place: int                  # 1-based finishing position
    group: int | None = None    # which group/pool within the phase, or None = overall standing
    nth: int | None = None      # with group None: the nth best of those who came `place`-th
    conference: int | None = None  # only this conference of a league
    after: int = 0              # leave out the top so many of every group, then count places
```

`best_of_place("pools", 3, 2)` writes the two best thirds as `nth` 1 and 2. Ranking across groups
goes by place in the group, then average tiebreaker scores per match (groups can differ in size),
then seed. A divisioned league is one bracket, so its overall ranking is its table, and teams from
different divisions are compared on that table too.

`wild_cards("season", 3, conference=0)` is `after=1`, places 1 to 3: the best three in conference 0 who
didn't win their division. Seeds go to the winners first, then the wild cards. A tie for a division
holds up its conference's wild cards, because whoever loses it joins them.

This is the promotion of pools' `_placeholder` to a first-class, serializable object. When a
source phase completes, a `SlotRef` resolves to a `Participant`; before that, it renders as a
named placeholder ("Pool A #1", "Swiss #3") for previews.

Convenience constructors (the ergonomic surface — authors rarely write `SlotRef` by hand):

```python
def all_of(phase: str) -> list[SlotRef]              # every finisher, seed-only
def top_of_each_group(phase: str, n: int) -> list[SlotRef]   # top-n of every group
def places(phase: str, lo: int, hi: int, group=None) -> list[SlotRef]
def place(phase: str, p: int, group=None) -> SlotRef
```

## 4. The wiring: `Qualification`

A boundary needs both *which* slots and *how they seed* into the target:

```python
@dataclass
class Qualification:
    sources: list[SlotRef]        # ragged is fine: 8 from high + 4 from low
    seeding: str = "snake"        # 'snake' | 'rank' | 'manual'  (library recommends; TO overrides)
    spares: list[SlotRef] = []    # who comes in when one player earns two of the sources
```

**Spares.** One player can earn two places from different phases, such as both halves of a season.
They keep the one listed first, and the first spare who isn't in already takes the other. Without
spares the phase is one player smaller. Which spares are needed isn't known until every source is
finished, so a phase with spares can't open early.

**One table over several phases.** A source can be `"spring+fall"`. `table_phase` stands in a
read-only phase whose bracket has both phases' matches, so every reference, tie and table works on it
as on any other. It ranks everyone in the last phase, by that phase's tiebreakers and divisions, and
adds the points adjusted in each. Records still never carry into a phase: the phases stay as they
were, and only the reader adds them up. The phases must be leagues or single round robins with the
same points system. A tie on it is settled under its own name, `break_tie(t, "spring+fall", ...)`.

**Reseeding is wiring too.** `reseeded(name, sources, teams)` returns a phase per round, each a
single elimination with `survivors` set to stop it after one round, and each fed by `top(previous,
n)` with `seeding="rank"`. Co-survivors rank by seed, so the next round pairs the best left with the
worst left. There is no second way to reseed inside a bracket.

`seeding`:

- `rank` — global rank-major order (all #1s, then all #2s, …), source order breaking ties.
- `snake` — `rank` plus the deeper-band rotation and same-source rematch-avoidance repair
  that `pool_seeding.qualifier_slot_order` already implements, generalized from "same pool"
  to "same source phase/group".
- `manual` — preserve `sources` order verbatim; the TO owns it (used after a `draft_phase`
  reorder).

## 5. Containers and public API

```python
@dataclass
class Phase:
    id: str
    format: str
    config: dict[str, Any]                       # the format's own kwargs
    entrants: Qualification | list[Participant]  # list = phase 0 (seeded from the field)
    groups: int = 1
    group_assignment: str | list = "snake"       # 'snake' by seed, 'same' as before, or rosters
    brackets: list[Bracket] = field(default_factory=list)
    state: BracketState = BracketState.DRAFT

@dataclass
class Tournament:
    phases: list[Phase]
    participants: list[Participant]
    config: dict[str, Any] = field(default_factory=dict)
```

Authoring uses a lightweight spec; phase 0 is built live, the rest start empty/`DRAFT`:

```python
t = generate_tournament(
    participants,
    phases=[
        # A grouped round-robin phase = two pools. No advancement count here:
        # who advances is decided by the next phase's Qualification.
        PhaseSpec("groups", "round_robin", groups=2),
        PhaseSpec("cut", "double_elim",
                  entrants=Qualification(
                      sources=all_of("groups#0") + top_of_each_group("groups#1", 4),
                      seeding="snake")),
    ],
)
```

Operations are the pools functions, generalized to take a target phase id. **Result
reporting does not change** — you drive each phase's `Bracket` with the existing
`report_result` / `advance_swiss_round`; only boundaries get new functions (exactly how pools
works today). Every operation returns a new `Tournament` (immutable-ish).

| Today (hardcoded 2-phase)          | Generalized                                  |
| ---------------------------------- | -------------------------------------------- |
| `generate_pools(...)`              | `generate_tournament(participants, phases=…)`|
| `draft_pools_to_bracket(pb, seed)` | `draft_phase(t, phase_id, new_seed_order=None)` |
| `preview_pools_bracket(pb)`        | `preview_phase(t, phase_id)`                 |
| `publish_bracket(pb)`              | `publish_phase(t, phase_id)`                 |
| `reseed_pools_to_bracket(pb)`      | `advance_phase(t, phase_id)` (draft+publish) |
| —                                  | `revert_phase(t, phase_id)` (tear back to DRAFT) |
| —                                  | `phase_results(t, phase_id) -> list[Ranked]` |

`phase_results` dispatches like `get_placements` already does
([advancement/placement.py:34](pybracket/advancement/placement.py:34)): grouped/round-robin/
swiss phases rank by `get_standings`, elimination phases by `get_placements`. That is the
function that resolves `SlotRef`s.

## 6. Phase lifecycle and readiness

Per-phase state reuses `BracketState` (`DRAFT` → `PUBLISHED` → `COMPLETE`).

- A phase is **draftable** iff every phase named by its `entrants` `SlotRef`s is `COMPLETE`, or
  with `early=True` at any time (§18).
- `draft_phase` resolves sources → seed order (per `Qualification.seeding`) → builds the
  phase's bracket(s) in `DRAFT`. `new_seed_order` overrides, flipping `seeding` to `manual`. It is the whole
  entry list, so it can also name a participant who did not qualify. A `DRAFT` can be drafted
  again, but a published phase is refused: only `revert_phase` discards results.
- `preview_phase` does the same with placeholder qualifiers and never requires sources to be
  played — it can cascade through *all* downstream phases for a full bracket preview.
- `publish_phase` re-settles and flips `DRAFT` → `PUBLISHED`.
- A phase becomes `COMPLETE` when `is_complete` holds for all its brackets, unlocking its
  dependents.

```
            sources COMPLETE
   (empty) ─────────────────▶ DRAFT ──publish_phase──▶ PUBLISHED ──all matches──▶ COMPLETE
      ▲        draft_phase      │                                                     │
      └──────────────────────── revert_phase ◀──────────────────────────────────────┘
```

**Groups that hold.** `group_assignment="same"` keeps everyone in the group they had in the phase
they come from, and a list of rosters sets the groups by hand. A league that keeps the groups of an
earlier league with the same `config` is the second half of a split season: `reverse_fixtures` gives
it the first half's matches in the same order, venues swapped, so nobody hosts the same opponent in
both. If the matches would differ (somebody left, or the first half was redrawn), it is scheduled
from scratch. Since neither its groups nor its matches depend on the order the first half finished in,
the first half can still be corrected while it is under way, as long as nobody leaves or joins. Neither can open early, because placeholders have no group.

## 7. Seeding at a merge

The default merge-seed is a small generalization of the existing pools seeder, **not** a
new algorithm. `qualifier_seed_order`
([seeding/pool_seeding.py:49](pybracket/seeding/pool_seeding.py:49)) already tolerates ragged
sources via `if rank < len(ranked_by_pool[pool])`. Feed it one ranked list per source:

```
sources  = [[H1..H8], [L1..L4]]           # high pool contributes 8, low contributes 4
advancement_count = max(len(s) for s in sources)   # = 8
qualifier_seed_order(sources, 8, snake_shuffle=True)
#  band 0: H1, L1   band 1: H2, L2 … band 3: H4, L4   band 4: H5 (low exhausted) … band 7: H8
```

Two generalizations to the existing code:

1. The rematch-avoidance repair (`repair_first_round`) keys on "same source phase/group"
   instead of "same pool" — same logic, broader notion of provenance. It trades entrants who
   finished nearest each other, so two pools of two cross over (A1 v B2, B1 v A2), and a bye
   never passes to someone who finished lower.
2. Source order is the priority used to break ties within a band (high pool ahead of low).

Whatever the default produces, the `DRAFT` → reorder → `publish` escape hatch lets the TO fix
it — the principle the library already follows.

## 8. Worked examples

("pools" below means a grouped round-robin phase — `round_robin, groups=N` — per §12.)

| Format the TO wants                  | Phases                                       | Key wiring |
| ------------------------------------ | -------------------------------------------- | ---------- |
| Pools → pools → bracket              | `[round_robin×g, round_robin×g, double_elim]`| each boundary `top_of_each_group(prev, n)` |
| Pools → qualifier → final            | `[round_robin×g, single_elim, double_elim]`  | final pulls qualifier top-k; *optionally* a consolation phase pulls the rest (one-to-many) |
| Swiss → top cut                      | `[swiss, single_elim]`                       | `places("swiss", 1, 8)` |
| **High / low pools → top cut**       | `[round_robin×2, double_elim]`               | `all_of("groups#0") + top_of_each_group("groups#1", 4)` |

The high/low asymmetry needs no special phase config: both pools are an ordinary
`groups=2` round-robin phase, and the difference ("high seeds everyone, low cuts to top-4")
is expressed entirely in the top-cut phase's `Qualification.sources` —
`all_of` the high group, `top_of_each_group(…, 4)` the low. The consumer decides who advances.
(Two separate single-group phases merging is equivalent and equally valid.)

## 9. Serialization

`Tournament` round-trips by extending the existing `bracket_to_dict` machinery
([utils/serialization.py](pybracket/utils/serialization.py)):

```
{ "participants": [...], "config": {...},
  "phases": [ { "id", "format", "config", "groups", "group_assignment", "state",
                "entrants": <seed list | Qualification dict>,
                "brackets": [ <bracket_to_dict> ... ] } ] }
```

`SlotRef` and `Qualification` are flat dataclasses — trivial to (de)serialize. This keeps the
Pyodide Bracket Studio bridge able to persist a whole tournament as one JSON blob.

## 10. Validation rules

- Phase ids unique; `Qualification` sources reference only **earlier** phases (topological,
  acyclic — enforced at `generate_tournament`).
- A `SlotRef.place` must be ≤ the source group's resolvable size; `group` must exist. (This
  is where the old `generate_pools` "advancement ≤ pool size" check now lives — per slot ref.)
- A phase's resolved entrant count must satisfy its format's constraints (e.g. ≥ 2).

## 11. Cross-phase edit / unwind policy

Decision: **lock upstream while a dependent is live — but only force a reset when advancement
actually changes.** The TO has ultimate authority between phases; the engine's job is to tell
them when a correction invalidates downstream play, not to babysit it.

When a result in a `COMPLETE` source phase is unwound or edited, recompute that phase's
resolved qualifier set and seeding for each dependent and compare:

- **Advancement unchanged** — a metadata-only edit, or a result that reorders only
  non-qualifiers, or one that leaves every qualifier and its seed identical → dependents stay
  intact. The source's per-phase record updates; nothing downstream moves.
- **Advancement changed** — a different participant qualifies, or a qualifier's seed into a
  dependent shifts → the affected dependent phases must be reverted with `revert_phase` (back
  to empty/`DRAFT`) before the source edit is accepted. No silent cascade through played-out
  brackets.

`revert_phase` is the explicit teardown valve. This generalizes today's pools invariant
("all sources complete before drafting") and keeps corrections honest.

**Implemented.** Two guarded operations + a query realize this:

- `edit_phase_result(t, phase_id, match_id, new_winner_id, *, group=0, …)` — `edit_result`
  a corrected result. It recomputes each *live* dependent's resolved qualifiers/seeding before
  and after the edit (via `_resolve`); if any changes (a different qualifier, or a qualifier's
  seed shifts) it raises and names the phases to `revert_phase` first. An advancement-neutral
  edit (only non-qualifiers reorder, or a no-op) is applied with dependents left intact. The
  corrected result must keep the source complete (else all live dependents are flagged).
- `unwind_phase_result(t, phase_id, match_id, *, group=0)` — a *pure* unwind (leaves the source
  incomplete). Refused while a live dependent holds somebody from that group; revert dependents
  first, or use `edit_phase_result`. A pool nobody has been seated from yet is free to change.
- `end_phase` / `end_tournament` (`tournament/ending.py`) end what won't be finished, bracket by
  bracket through `end_bracket`. An ended phase is complete, so its dependents can be drafted.
  `settle` (a `SettlePolicy`) says how to rank pools whose players played different numbers of
  matches. Finished pools are left alone unless named with `group`.
  `resume_phase` is refused while a dependent is live, for the same reason as an unwind.
- `edit_changes_advancement(...)` / `dependent_phases(t, id, *, transitive=, live_only=)` —
  side-effect-free queries (a UI can preview the revert set before committing).

The blocked set returned is the changed dependents *plus everything live transitively below
them*, so the TO reverts the whole stranded subtree in one pass. Tests: the §11 block in
`tests/test_tournament.py` (neutral edit keeps dependents; advancement-changing edit and pure
unwind are blocked; revert unblocks both).

## 12. No `PoolsBracket` — decompose, don't wrap

`PoolsBracket` does **not** survive into this model. It is the only multi-phase composite the
library blesses today, and once `Tournament` exists, singling out pools→bracket is arbitrary
special-casing — why bless it but not Swiss→cut or pools→pools? Keeping it means two parallel
code paths (its bespoke draft/publish vs. the generic phase ops) that drift, two test
surfaces, and two ways to express one thing. Good practice favors one orthogonal primitive.
No backwards-compatibility shim is kept (the frontend will be updated to the new API).

Decompose it into its genuinely reusable parts, which **do** stay:

- **The pools *format*** — but only as a *grouped round-robin phase*
  (`format="round_robin", groups=N`). It is the parallel groups **only**; the elimination it
  used to bundle is now just the next phase. `groups` is orthogonal to format (grouped Swiss
  pods, wave brackets are the same mechanism), so "pools" need not be a distinct format at all.
- **The pool-seeding algorithms** — `seeding/pool_seeding.py` (snake assignment, qualifier
  seeding, rematch repair) is reusable domain logic, not a preset. It powers the grouping step
  and the snake `Qualification.seeding`.

What goes: the `PoolsBracket` dataclass and its five functions (`generate_pools` /
`draft_pools_to_bracket` / `preview_pools_bracket` / `publish_bracket` /
`reseed_pools_to_bracket`), fully subsumed by `generate_tournament` + the generic phase ops.

The pools→bracket **shortcut** ("give me a 2-phase pools tournament in one call") is a *recipe,
not a library type*. It lives in the frontend bridge (or an `examples/` recipe) and, if
offered, returns a plain `Tournament` — never a new type.

## 13. Required engine changes

- **`state=DRAFT` on every generator.** `build_single_elim`, `build_double_elim`, and
  `generate_round_robin` already accept `state`; `generate_swiss` and `generate_gauntlet`
  do not. They need the same plumbing (build without settling until `publish_phase`) so any
  format can be a non-leaf phase target. (Lower priority for formats only ever used as the
  first phase.)
- **A `_build_phase_bracket(format, entrants, config, groups, state)` dispatcher**, the
  generalization of `pools._build_elimination`, routing to each format's generator.
- **`phase_results` dispatcher** wrapping `get_standings` / `get_placements`.

## 14. Testing plan

- `SlotRef` resolution: overall vs per-group, before/after completion (placeholder vs real).
- Merge seeding: equal sources, ragged sources, same-source rematch avoidance, manual override.
- Lifecycle: draftable gating, draft→publish→complete, preview cascade with placeholders.
- Unwind policy: metadata/non-qualifier edit leaves dependents intact; a qualifier/seed change
  requires reverting dependents first, and is rejected until they are reverted.
- Serialization round-trip of a full multi-phase tournament.
- End-to-end: each of the four §8 examples plus the high/low merge, played to a champion.
- Port `tests/formats/test_pools.py` to the 2-phase `Tournament` shape (no `PoolsBracket`),
  proving the decomposition preserves the snake-seed and qualifier behaviour.

## 15. Resolved decisions

1. **Double-entry guard — none needed.** A participant may appear in two downstream phases
   (championship + redemption, etc.). Records are per-phase and never carry forward to change
   results, so there is nothing to corrupt; a tournament-total is the sum of phase records via
   `phase_results`. No validation guard.
2. **Full DAG** — confirmed. Many-to-one merges and one-to-many splits are both first-class.
3. **TO has ultimate authority between phases** — confirmed; the engine only gates resets when
   advancement actually changes (§11).
4. **Naming: `Phase`** — matches start.gg vocabulary and disambiguates from the in-bracket
   "stage"/round usage already in SPEC.md.

### Still open

Nothing.

**Resolved 2026-07-16 — record carry-over: won't do.** (Seeding a phase's matches with prior
wins/points, so a group stage's record follows a team into the playoff table.) Phases stay
seed-only. Records are per-phase and never carry forward to change results, which is exactly what
makes the rest of the engine simple: no phase's outcome can be invalidated by an edit upstream of
it, and the double-entry guard is unnecessary (§15.1). A caller who wants a tournament-total
already has one — sum the phase records via `phase_results`. Carry-over would buy a niche
presentation feature at the cost of that invariant.

## 16. Stopping a phase at top-N

A phase need not run to a single champion. Two separate mechanisms, only one of which is new:

- **Cut (downstream selection)** — the phase plays to its *natural* end and the next phase
  pulls top-N via `Qualification`. Works for **every** format: round-robin / Swiss expose a
  full ranking; elimination exposes one via `get_placements`. This already covers
  Swiss→top-cut, pools→bracket, pools→pools — no new code beyond the spine. "Stop a Swiss at
  top-N" is just its round count plus a downstream cut.
- **Truncation (early stop)** — the bracket itself ends before crowning a champion: a bracket
  played *down to N survivors* who then switch into a different phase (a "qualifying bracket").
  Well-defined for **single_elim** and **double_elim**, at each format's natural round
  boundaries (the "neatly resolvable" constraint, validated). The N survivors advance as
  equal-ranked qualifiers. `gauntlet` has no clean mid-run top-N, so it runs to completion and
  you cut from placements.

A phase with no dependents is simply **terminal** — the tournament ends there.

**Implemented (single_elim).** `build_single_elim(..., survivors=N)` /
`generate_single_elim(..., survivors=N)` build a truncated bracket: `build_standard_bracket`
gained a `max_rounds` cap, so only the rounds needed to leave `N` co-survivors are emitted
(their matches have no next pointer). `survivors` must be a power of two with
`2 <= survivors < field`; where the field isn't a power of two the top seeds have byes, and count
as survivors if they rest in the last round played. It is incompatible with
`third_place_match` / `bye_rounds` / `protected_seeds`. A dedicated `_truncated_placements`
ranks the survivors at the top (`"Top N"`, ordered by seed) with everyone else placed by the
round they lost.

**Implemented (double_elim).** `build_double_elim(..., survivors=N)` /
`generate_double_elim(..., survivors=N)`. The cutoffs differ from single-elim: winners-bracket
matches eliminate nobody and each losers-bracket match eliminates exactly one player, so "N
still alive" is well-defined only at the **losers-bracket round boundaries** — *not* the powers
of two. `double_elim_survivor_options(field_size)` returns them (8 → `[6, 4, 3, 2]`; 16 →
`[12, 8, 6, 4, 3, 2]`), and is the public way to ask what a field supports. `_truncate_double_elim`
keeps LB rounds `1..j` plus the WB rounds that feed them, drops the rest (including the grand
final and reset), and severs pointers into dropped matches so kept matches become terminal.
`_truncated_de_placements` ranks co-survivors in two tiers — winners-bracket survivors (no
losses) ahead of losers-bracket survivors (one loss), seed-ordered within each tier, all
labelled `"Top N"` — with everyone else ranked by the LB round they exited in (later = better).
Restrictions: power-of-two field, no `bye_rounds` / `protected_seeds`.

Both record `config["truncated_to"] = N` and make `get_winner` return `None`. In a `Tournament`,
set it via the phase `config` (`PhaseSpec("qual", "double_elim", config={"survivors": 4})`); the
downstream phase pulls the survivors with `top("qual", 4)`. Tests:
`tests/formats/test_truncation.py` + `test_qualifier_bracket_to_final`. `gauntlet` truncation
remains out of scope.

## 17. One placement for the whole event

Each phase ranks only its own entrants. `tournament_placements(t)` ranks everyone, once every
phase is complete:

- **Deeper phases first.** A phase's depth is one more than its deepest source, so the playoff
  bracket's finishers come before anyone who went out in pools. Phases at the same depth (a gold
  and a silver bracket drawn from the same pools) rank in declared order; `phase_order=` overrides.
- **Within a phase, tiers by place in group.** With four pools, the four third-placed players
  share a tier. A divisioned league's divisions are its groups. An elimination bracket's ties
  ("Top 8") are one tier.
- **Labels follow `get_placements`.** A tier's members take consecutive positions in seed order
  and share a "Top N" label; a lone finisher gets an ordinal. `eliminated_in` names the phase,
  and the round where the phase's placement knows it.

Each participant is placed by the first (deepest) phase that ranks them. Anyone no phase ranks
(expunged from a league) is left out.

## 18. Seats: ties at the cut, and opening pool by pool

`tournament/qualifying.py` resolves a `Qualification` into **seats**: finishing positions ("2nd in
pool 1", "best third") in seed order. The seed order depends only on the wiring, never on who fills
a seat, and rematch repair works on which pool a seat comes from. That is what makes the rest work:

- **`early=True`** builds the bracket from the seats. One nobody has earned yet holds a placeholder
  with a negative id, listed in `config["awaiting"]`, and a match with one in it stays `PENDING`.
  `fill_phase` replaces placeholders with players and moves nothing, so the bracket is the one that
  waiting would have built. `tests/test_event_day_random.py` checks that on random events.
- **Refused early:** wiring that could take one player two ways (whose seat it is would change as
  pools finish), a hand-made seed order, and gauntlets where a seed picks its opponent.
- **A tie at the cut** is a group of level players of whom only some go through. It raises
  `CutoffTieError` unless `ties="seed"`; opened early, those seats just wait. A ruling from
  `break_tie` is kept in `Tournament.config["tie_orders"]` and applies only while exactly those
  players are level, so a corrected result can't leave a stale one behind.
- **The §11 gate compares seats.** An act on a source phase is refused if it would change somebody
  already seated. Waiting seats hold nobody, so the pools still playing are free to change.
- **A seat nobody is left to earn** (a pool of three where two withdrew) goes to one of the players
  who withdrew, so the opponent gets a forfeit win rather than waiting forever.
