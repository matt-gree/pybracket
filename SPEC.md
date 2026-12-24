# pybracket — Implementation Specification

A storage-agnostic, game-agnostic Python library for tournament bracket management.
Supports single elimination, double elimination, round robin, Swiss, pools, and gauntlet formats.

---

## Agent Instructions — Read Before Writing Any Code

Before writing a single line of implementation, the implementing agent must:

1. **Read all open issues and open PRs** on the reference repository:
   [https://github.com/Drarig29/brackets-manager.js](https://github.com/Drarig29/brackets-manager.js)
   Use these to understand known edge cases, unimplemented features, known bugs, and design
   decisions that were deliberately deferred. The goal is to not repeat their mistakes and to
   understand where their implementation falls short so pybracket improves on it.

2. **Read the following reference materials** before implementing each subsystem:

   **Swiss / Dutch Pairing (required before implementing `pairing/`):**
   - [FIDE Handbook C.04.3 — FIDE (Dutch) System](https://handbook.fide.com/chapter/C0403202602)
   - [FIDE General Handling Rules for Swiss Tournaments](https://handbook.fide.com/chapter/GeneralHandlingRulesForSwissTournaments202507)
   - [FIDE C.04 Swiss Rules — Full PDF](https://www.rrweb.org/javafo/C04.pdf)
   - [Wikipedia: Swiss-system tournament](https://en.wikipedia.org/wiki/Swiss-system_tournament)

   **Seeding Theory (required before implementing `seeding/`):**
   - [Optimal Seedings in Elimination Tournaments — Moldovanu et al.](https://www.econ.uni-bonn.de/micro/en/moldovanu/publications-1/seed-final.pdf/@@download/file/seed-final.pdf)
   - [Optimal Seedings Revisited — Springer](https://link.springer.com/article/10.1007/s40505-014-0030-z)
   - [A Theory of Knockout Tournament Seedings — Heidelberg](https://www.uni-heidelberg.de/md/awi/forschung/dp600.pdf)
   - [Who Can Win a Single-Elimination Tournament? — arXiv](https://arxiv.org/abs/1511.08416)
   - [Competitive Intensity and Quality Maximizing Seedings — Springer](https://link.springer.com/article/10.1007/s10878-017-0164-7)

   **Tournament Design Broadly (read for overall architecture):**
   - [Tournament Design: A Review from an OR Perspective — arXiv 2024](https://arxiv.org/pdf/2404.05034)
   - [The Efficacy of Tournament Designs — arXiv](https://arxiv.org/pdf/2103.06023)

   **Double Elimination Structure (required before implementing `formats/double_elim.py`):**
   - [Wikipedia: Double-elimination tournament](https://en.wikipedia.org/wiki/Double-elimination_tournament)
   - [Tournament Mechanics: A Primer — Smashboards](https://smashboards.com/threads/tournament-mechanics-a-primer.124132/)

3. **Read the brackets-manager.js source** as a reference implementation. Pay particular attention to:
   - `src/helpers.ts` — core bracket generation and placement algorithms
   - `src/base/stage/creator.ts` — stage creation and bye handling
   - `src/base/updater.ts` — match advancement logic
   - `test/double-elimination.spec.js` — double elimination edge cases
   - `test/update.spec.js` — result reporting and advancement
   - `test/single-elimination.spec.js` — single elimination edge cases

   Do **not** copy TypeScript verbatim. Port logic and translate tests to pytest.

---

## Attribution

pybracket is informed by and partially derived from
[brackets-manager.js](https://github.com/Drarig29/brackets-manager.js) by
[Drarig29](https://github.com/Drarig29), released under the MIT License.

The implementing agent must:
- Include the original MIT copyright notice from brackets-manager.js in `LICENSE` alongside
  the pybracket copyright notice.
- Include an "Acknowledgements" section in `README.md` crediting brackets-manager.js,
  its author, the FIDE Dutch pairing specification, and the academic seeding papers listed above.

---

## Design Principles

1. **Storage-agnostic.** The library never reads from or writes to a database. All operations
   accept Python dataclasses and return Python dataclasses. The caller handles persistence.

2. **Game-agnostic.** No game-specific logic. Rio-specific stats (run differential, etc.) are
   supported via the extensible `Participant.stats: dict` and `StatTiebreaker` — the library
   never references game-specific field names by name.

3. **Immutable-ish operations.** `report_result()`, `unwind_result()`, and round-advancing
   functions return a new `Bracket` instance rather than mutating in place. This makes the
   library easier to test, easier to reason about, and allows the caller to diff before/after
   to determine what changed.

4. **Library recommends, TO overrides.** Anywhere there are multiple valid interpretations
   (pool sizes, Swiss round count, bye assignment, pool snake shuffle), the library provides
   a sensible default with a clear override mechanism. No silent magic.

5. **Pytest throughout.** Tests are written alongside implementation — not after. Every format,
   every edge case, every pairing rule has a corresponding test. Tests derived from the FIDE
   handbook, the academic papers, and the brackets-manager.js test suite are clearly commented
   with their source.

6. **Type hints everywhere.** Python 3.10+. Full annotations on all public and private
   functions. Use `from __future__ import annotations` in all files. Run `mypy` in strict mode.

7. **No external runtime dependencies.** The core library (`pybracket/`) must have zero
   third-party runtime dependencies. `pytest`, `hypothesis`, `mypy`, and `ruff` are dev
   dependencies only.

---

## Repository Structure

```
pybracket/
├── __init__.py        # the public API: re-exports only
├── models/            # plain dataclasses and enums
├── formats/           # generate_* builders, Swiss rounds, late entry, league options
│   └── registry.py    # the one table of formats: generate by name, phase configs, rebuilds
├── advancement/       # engine (results, unwinds), queries, placement
├── tiebreakers/       # standings and the tiebreaker chain
├── pairing/           # Swiss pairing: Dutch, Monrad, Buchholz fold
├── seeding/           # seed orders, pools, byes
├── scheduling/        # league seasons: who plays whom, when, and who hosts
├── tournament/        # multi-stage: wiring, phases, corrections, placements
├── operations.py      # who is in a bracket: reseed, late entry, publish, rename
├── series.py          # best-of settings
├── withdrawal.py      # withdraw, reinstate, substitute
├── play.py            # play_out: a whole event in one call
├── render.py          # text drawing, behind print(bracket)
├── invariants.py      # structural checks before saving
├── changes.py         # what an operation changed, as rows
├── naming/            # round names
└── utils/             # serialization, validation, math
examples/              # runnable, and run by the tests
tests/                 # mirrors the package
```

---

## Data Models

All models are Python `dataclass` instances. Use `@dataclass(frozen=False)` — the
immutability guarantee comes from the functional API returning new instances, not from
frozen dataclasses (which don't compose well with lists).

### `enums.py`

```python
class MatchStatus(Enum):
    PENDING    = 'pending'     # Waiting on a prior match to resolve
    READY      = 'ready'       # Both participants known, match can be played
    BYE        = 'bye'         # Auto-advance, no game played
    COMPLETED  = 'completed'   # Result reported

class BracketSide(Enum):
    WINNERS      = 'winners'
    LOSERS       = 'losers'
    GRAND_FINAL  = 'grand_final'

class AdvancementType(Enum):
    RESULT    = 'result'    # Normal match result
    BYE       = 'bye'       # Planned bye (no opponent)
    FORFEIT   = 'forfeit'   # Opponent no-showed or withdrew mid-match
    WALKOVER  = 'walkover'  # Opponent disqualified
    DOUBLE_FORFEIT = 'double_forfeit'  # Neither side turned up: no winner, both lose

class BracketState(Enum):
    DRAFT      = 'draft'      # TO still editing seeds/config, not started
    PUBLISHED  = 'published'  # Bracket locked, matches being played
    COMPLETE   = 'complete'   # All matches resolved

class PairingMethod(Enum):
    MONRAD = 'monrad'
    DUTCH  = 'dutch'
```

### `participant.py`

```python
@dataclass
class Participant:
    id: Any                              # Caller-defined. int, UUID, str — library is agnostic.
    seed: int                            # 1-indexed. Seed 1 = best.
    name: str
    stats: dict[str, Any] = field(default_factory=dict)
    # stats holds caller-defined values for tiebreakers, e.g.:
    # {'run_differential': 12, 'runs_scored': 45, 'glicko_rating': 1823}
```

### `match.py`

```python
@dataclass
class Match:
    id: int
    round_number: int
    bracket_side: BracketSide
    participant1_id: Any | None          # None = slot not yet filled (PENDING) or BYE
    participant2_id: Any | None
    winner_id: Any | None
    loser_id: Any | None
    advancement_type: AdvancementType | None
    next_winner_match_id: int | None     # Where winner advances to
    next_loser_match_id: int | None      # Where loser drops (double elim only)
    status: MatchStatus
    best_of: int = 1                     # BO1 default; TO can set per match or per round
    metadata: dict[str, Any] = field(default_factory=dict)
    # metadata: caller attaches game IDs, timestamps, scores, etc.
    # Library never reads metadata. It is returned as-is in unwind signals.
```

### `round.py`

```python
@dataclass
class Round:
    number: int
    bracket_side: BracketSide
    match_ids: list[int]
    name: str                            # Human-readable. See naming/round_names.py
    best_of: int | None = None           # If set at round level, overrides match defaults
```

### `bracket.py`

```python
@dataclass
class Bracket:
    format: str                          # 'single_elim', 'double_elim', etc.
    state: BracketState
    participants: list[Participant]
    matches: list[Match]
    rounds: list[Round]
    config: dict[str, Any]
    # config keys by format:
    #   single_elim:  third_place_match (bool)
    #   double_elim:  grand_final_reset (bool)
    #   swiss:        rounds (int), pairing_method (PairingMethod),
    #                 tiebreakers (list[str]), allow_bye (bool),
    #                 accelerated_rounds (int)
    #   round_robin:  times (int; 2 = every pair meets twice)
    #   any standings format: points_system (PointsSystem: win, draw, loss, and (winner, loser)
    #                 points by series score, `scores`, or by reported label, `decided_in`)
    #   pools:        num_pools (int), advancement_count (int),
    #                 bracket_format (str), snake_shuffle (bool)
    #   gauntlet:     style ('single' | 'dual'), opponent_choice (bool),
    #                 choice_scope ('round' | 'semifinals')
```

### `standing.py`

```python
@dataclass
class Standing:
    participant_id: Any
    rank: int
    wins: int
    losses: int
    advancement_type_counts: dict[AdvancementType, int]
    # Tracks how many results were by forfeit, walkover, bye, or normal result.
    # Callers can decide whether to include forfeits in win/loss display.
    tiebreaker_scores: dict[str, float]  # Keyed by tiebreaker class name
```

### `placement.py`

```python
@dataclass
class Placement:
    participant_id: Any
    position: int          # 1st, 2nd, 3rd, 4th, etc.
    position_label: str    # '1st', 'Top 4', 'Top 8', etc.
    eliminated_in: str     # Round name where participant was eliminated
```

---

## Public API

All of these are importable from the top-level `pybracket` package.

### Generation

```python
def generate_single_elim(
    participants: list[Participant],
    third_place_match: bool = False,
    protected_seeds: int = 0,        # Top N seeds guaranteed not to meet until their
                                     # natural round (e.g., 4 = top 4 can't meet until semis)
) -> Bracket

def generate_double_elim(
    participants: list[Participant],
    grand_final_reset: bool = True,
    protected_seeds: int = 0,
    *,
    losers_start: int = 0,               # This many of the lowest seeds start in losers
    drops: str | list | None = None,     # Where WB losers drop: "late_rematch_order" (default), "challonge", or a list
) -> Bracket

def generate_round_robin(
    participants: list[Participant],
    tiebreakers: list[Tiebreaker] | None = None,
) -> Bracket

def generate_swiss(
    participants: list[Participant],
    rounds: int | None = None,           # None → use recommend_swiss_rounds()
    pairing_method: PairingMethod = PairingMethod.DUTCH,
    tiebreakers: list[Tiebreaker] | None = None,
) -> Bracket

def generate_gauntlet(
    participants: list[Participant],
    style: Literal['single', 'dual'],
    opponent_choice: bool = False,       # Higher seed can choose opponent each round
    choice_scope: Literal['round', 'semifinals'] = 'round',
) -> Bracket
```

> **Pools are not a format.** What used to be `generate_pools` is now a *grouped round-robin
> phase* of a multi-stage `Tournament` (see below). `Phase(format="round_robin", groups=N)`
> builds the pools; a later elimination phase pulls the survivors.

### Multi-Stage Tournaments

A `Tournament` chains phases of heterogeneous formats; `groups` is orthogonal to format
(round-robin × N = pools, single-elim × N = wave brackets). See `MULTISTAGE_DESIGN.md`.

```python
def generate_tournament(
    participants: list[Participant],
    phases: list[PhaseSpec],             # phase 0 seeds from the field; later phases wire up
) -> Tournament

# Boundary lifecycle (generalizes the old pools-to-bracket flow):
def draft_phase(t: Tournament, phase_id: str, new_seed_order: list[Any] | None = None,
                *, ties="refuse", early=False) -> Tournament
def preview_phase(t: Tournament, phase_id: str) -> Tournament   # placeholder qualifiers
def publish_phase(t: Tournament, phase_id: str) -> Tournament
def advance_phase(t: Tournament, phase_id: str, new_seed_order=None,
                  *, ties="refuse", early=False) -> Tournament       # draft+publish
def fill_phase(t: Tournament, phase_id: str, *, ties="refuse") -> Tournament
                                         # seat new qualifiers in a phase opened with early=True
def enter_participant(t, phase_id, participant, *, group=None, bye_credit=None,
                      against=None) -> Tournament

# Players level across a cut (draft_phase raises CutoffTieError unless ties="seed"):
def cutoff_ties(t: Tournament, phase_id: str) -> list[CutoffTie]
def break_tie(t: Tournament, phase_id: str, order: list[Any]) -> Tournament
def set_phase_tiebreakers(t: Tournament, phase_id: str, tiebreakers) -> Tournament
def play_tiebreak(bracket: Bracket, participant_ids, *, best_of=1) -> Bracket
def cancel_tiebreak(bracket: Bracket) -> Bracket
def set_tiebreakers(bracket: Bracket, tiebreakers) -> Bracket

# Points taken off somebody in a table, or given to them (0 takes it back):
def adjust_points(bracket: Bracket, participant_id, amount, *, reason=None) -> Bracket
def adjust_phase_points(t: Tournament, phase_id, participant_id, amount, *, reason=None) -> Tournament

def revert_phase(t: Tournament, phase_id: str) -> Tournament    # tear a dependent back to DRAFT
def phase_results(t: Tournament, phase_id: str, group: int | None = None) -> list[Ranked]

# SlotRef constructors for a Qualification's sources (spec = "phase" or "phase#group"):
all_of(spec) / top(spec, n) / top_of_each_group(phase, n) / places(spec, lo, hi) / place(spec, p)
best_of_place(phase, p, n)               # the best n of those who finished p-th in their group
wild_cards(phase, n, after=1)            # the next best n once every group's top `after` are in
# top, best_of_place and wild_cards take conference= for one conference of a league
# phase can be "spring+fall": one table over the matches of both
phase_standings(t, phase_id, group=None, conference=None) -> list[Standing]
reseeded(name, sources, teams) -> list[PhaseSpec]    # a playoff reseeded after every round
```

### Result Reporting

```python
def report_result(
    bracket: Bracket,
    match_id: int,
    winner_id: Any,
    advancement_type: AdvancementType = AdvancementType.RESULT,
    metadata: dict | None = None,        # Caller attaches game ID, score, etc.
) -> Bracket                             # New bracket with updated state

def report_double_forfeit(bracket: Bracket, match_id: int, *, metadata=None) -> Bracket

def report_choice(
    bracket: Bracket,
    match_id: int,
    chosen_opponent_id: Any,             # Gauntlet opponent choice by higher seed
    *, audit: Audit | None = None,       # recorded as a "report_choice" event
) -> Bracket

def play_out(
    bracket: Bracket,
    pick: Callable[[Participant, Participant], Participant | None] = <better seed>,
) -> Bracket
# Plays every remaining match in one call; None from pick is a draw. Same board and history as
# reporting each match, for one copy of the board per wave instead of one per match.

def edit_result(
    bracket: Bracket,
    match_id: int,
    winner_id: Any | None,               # None = a draw, where draws are enabled
    advancement_type: AdvancementType | str | None = None,   # None = keep it
    metadata: dict | None = None,        # merged into what is there
    stats: dict | None = None,           # replaces what is there
    *, audit: Audit | None = None,
) -> tuple[Bracket, list[UnwindSignal]]
# Same winner: only this match changes, and everything played since stands.
# Different outcome: unwind_result + report_result as one act.

def edit_game(bracket, match_id, game_number, winner_id, *, stats, metadata, mode, audit)
    -> tuple[Bracket, list[UnwindSignal]]
# The same for one logged game of a series. Later matches are cleared only if the match's own
# outcome changes; games the corrected series never needed are dropped and signalled.

def end_series(bracket, match_id, winner_id=None, *, advancement_type, metadata, audit) -> Bracket
def resume_series(bracket, match_id, *, audit) -> tuple[Bracket, list[UnwindSignal]]
def end_bracket(bracket, winner_id=None, *, settle="total", no_shows=None, audit) -> Bracket
def ending_options(bracket, no_shows=None) -> dict[SettlePolicy, list[Standing]]
def find_no_shows(bracket) -> list[Any]
def resume_bracket(bracket, *, audit) -> Bracket      # the board exactly as it was
def end_phase(
    t, phase_id, winner_id=None, *, group=None, settle="total", no_shows=None, audit
) -> Tournament
def resume_phase(t, phase_id, *, group=None, audit) -> Tournament
def end_tournament(t, *, settle="total", audit) -> Tournament
def resume_tournament(t, *, audit) -> Tournament

def unwind_result(
    bracket: Bracket,
    match_id: int,
) -> tuple[Bracket, list[UnwindSignal]]
# UnwindSignal: dataclass containing match_id, metadata and logged games of every match
# that was invalidated downstream. Caller uses this to scrub game records.
```

### Querying

```python
def get_ready_matches(bracket: Bracket) -> list[Match]
def get_standings(bracket: Bracket) -> list[Standing]
def get_placements(bracket: Bracket) -> list[Placement]
def is_complete(bracket: Bracket) -> bool
def get_winner(bracket: Bracket) -> Participant | None
def get_participant(bracket: Bracket, participant_id: Any) -> Participant | None
def get_match(bracket: Bracket, match_id: int) -> Match | None
def match_rows(what, match_ids=None, *, phase=None, group=None) -> list[MatchRow]   # flat, stable
def render(what: Bracket | Tournament) -> str   # text drawing, for reading; also str(bracket)
```

### Swiss-specific

```python
def recommend_swiss_rounds(participant_count: int) -> int
# Returns ceil(log2(n)). Always provide this recommendation to the TO.

def advance_swiss_round(bracket: Bracket) -> Bracket
# Generates next round's pairings using the configured pairing method.
# Raises if current round is not fully complete.
```

### Reseeding

```python
def reseed(
    bracket: Bracket,
    new_seed_order: list[Any],           # participant_ids in new seed order
) -> Bracket
# Valid in DRAFT state (before bracket starts) or at a phase transition.
# Raises BracketStateError if bracket is PUBLISHED and matches have been played.
```

The pool → bracket transition is now `draft_phase` / `publish_phase` / `advance_phase` on a
`Tournament` (see Multi-Stage Tournaments). `new_seed_order` overrides the library's snake
seed at the boundary, exactly as before.

### Changing the field (signup window)

```python
def with_participants(
    bracket: Bracket,
    participants: list[Participant],     # the new field, seeds as given
    audit: Audit | None = None,
) -> Bracket
# Regenerates the bracket around a changed entrant list — the DRAFT signup-window ergonomic.
# Same state rules as reseed (until the first result); keeps config, state, and history.
# Refuses a manual-fixtures league (its schedule names ids the library didn't choose):
# regenerate those with generate_league(..., fixtures=...).
```

### Best-of Configuration

```python
def set_best_of(
    bracket: Bracket,
    best_of: int,                        # Set globally
    round_overrides: dict[int, int] | None = None,  # {round_number: best_of}
    *,
    side_overrides=None,                 # {("winners", -1): best_of}
    matchup_overrides=None,              # league: {"division": best_of, (0, 1): best_of}
    pair_overrides=None,                 # league, round robin: {(id, id): best_of}
) -> Bracket
# Can only be called in DRAFT state or before a round begins.
```

### Utilities

```python
def recommend_swiss_rounds(participant_count: int) -> int
def next_power_of_2(n: int) -> int
def recommend_pool_count(participant_count: int, target_pool_size: int = 4) -> int

# Serialization
def bracket_to_dict(bracket: Bracket) -> dict
def bracket_from_dict(data: dict) -> Bracket
def bracket_to_json(bracket: Bracket) -> str
def bracket_from_json(json_str: str) -> Bracket
```

---

## Format-Specific Implementation Notes

### Single Elimination

- Bracket size is always the next power of 2 above participant count.
- Bye assignment: top seeds receive byes. Seed 1 gets a bye before seed 2, etc.
- Standard seeding positions: 1 vs 2^n, 2 vs (2^n - 1), with bracket-optimized ordering
  ensuring the best seeds can only meet in the later rounds their seeding implies.
- Protected seeds: if `protected_seeds=4`, seeds 1–4 are guaranteed to be on different
  quarter-bracket paths so they cannot meet before the semifinals.
- Optional third-place match: losers of both semifinal matches play. Always the last match
  in the `rounds` list.
- `next_loser_match_id` is always `None` — there is no losers bracket.

### Double Elimination

- **Structure**: alternating rounds of incoming (WB losers merge with LB survivors) and
  survivors-only rounds.
- **Loser drop positions**: late-rematch order (`formats/drop_order.py`). Two players who met in
  winners can meet again once both have dropped into the same section of the losers bracket. By
  losers round `R` of a full bracket, `R // 2 + 1` of the matches on one player's path have
  dropped, so a rematch is possible once that is more than the matches in the round. No order does
  better, with or without byes, and this one reaches it. It moves match `m` of each drop round to
  place `m ^ s`, where `s` is the round's number in binary, read backwards: 4, 1, 1, 0 for 32
  players. Challonge's order (7, 1, 1, 0) is as late up to 128 players, but reversing the first of
  those rounds instead of swapping its halves is less fair, mostly when there are byes. With
  double byes the first drop is picked to even out the wins needed. `drops` sets any other order.
- **Losers start**: `losers_start=N` seats the N lowest seeds in the first losers round. The best
  of them meet the weakest losers expected from the first winners round, and the other way round.
  With so few that nobody plays that early, or so many that they need extra rounds first, they are
  seeded among themselves. With `drops` set by hand they start where a double-size bracket would
  have them after its first round.
- **Grand final reset**: always generate the reset match slot. If `grand_final_reset=True`,
  the reset match starts as `PENDING` and is activated (set to `READY`) if the losers bracket
  finalist wins the first grand final match. If `grand_final_reset=False`, the slot is
  generated but immediately skipped on losers finalist victory.
- **Placement**: loser of grand final = 2nd. Winner of losers final (who lost grand final) = 2nd
  if reset occurs and they win. Eliminated in losers R1 = last place band. Build placement
  bands by elimination round.
- **`get_ready_matches()`**: this was an open issue in brackets-manager.js for double elim.
  Implement it correctly from the start — a match is READY when both `participant1_id` and
  `participant2_id` are filled and `status == READY`.

### Round Robin

- Generate all pairings using the circle method (rotate all participants except the first
  each round). This is the standard O(n) round-robin pairing algorithm.
- If participant count is odd, one participant gets a bye each round (rotates through all).
- Standings order: wins first, then tiebreakers in configured order.
- Round robin is always fully generated at creation time (unlike Swiss).

### Swiss

- **Round count**: library recommends `ceil(log2(n))`. TO sets final count. Store in config.
- **Pairing methods** — TO chooses at generation time:
  - **Monrad**: pair by current standings, top vs top+1, etc. Simple, fast.
  - **Dutch (FIDE)**: implement per FIDE Handbook C.04.3. Handles floats, downfloats,
    color preferences (irrelevant for most games but structure is needed), and avoids
    rematches. This is the reference algorithm — implement it precisely per the handbook.
  - **Buchholz (esports/CS-Major)**: round 1 splits by seed like Dutch; later rounds order
    each score group by Buchholz (hardest schedule first, seed breaking ties) and pair the
    group's ends inward, with the same rematch avoidance and downfloats.
- **Accelerated pairing**: `accelerated_rounds=N` gives the top half of the field by seed
  one virtual win in pairing scores for the first N rounds (scaled to `points.win` when a
  points system is set). Pairing-only — standings never see the virtual point. Simplified
  from FIDE C.04.5; the Baku fade-out is not modelled.
- **Late entry**: `add_participant` joins a newcomer to a started Swiss event; the next
  `advance_swiss_round` pairs them, and missed rounds score zero (FIDE default) — or
  `bye_credit=` awards a bye per missed round (`ByeCredit.WIN`/`DRAW`/`ZERO`). Refused
  once the final round is paired. Other formats reshape pre-play via `with_participants`.
- **Requested byes**: `advance_swiss_round(byes={pid: ByeCredit})` sits named players out
  of the round on awarded byes — full point, half point (draw-equivalent, so it maps to
  any points scale), or zero. The credit lives on the bye match (`Match.bye_credit`);
  structural byes carry none and score the format default. Any bye holder is passed over
  for the pairing-allocated bye later (FIDE C.04.2).
- **Manual pairings**: `advance_swiss_round(pairings=[(a, b), ...])` builds the round
  exactly as given — the escape hatch for pairing rules the library does not model
  (mirrors `generate_league(fixtures=)`). Every active player must appear exactly once
  across `pairings` and `byes`; rematches and repeated full-point byes are refused unless
  `allow_repeats=True`.
- **Odd player bye**: each round, the lowest-ranked player who has not yet received a bye
  gets one. Track bye history in `Standing`. The bye **scores as a win** (FIDE full-point
  bye; MTG scores it 2-0): it counts toward `Standing.wins` and toward the score later
  rounds are paired from, but records no opponent, so Buchholz and head-to-head never see
  it. This is Swiss-specific — a round-robin bye is the circle method's rest slot and an
  elimination bye is seed placement; neither scores.
- **Rounds are generated lazily**: `advance_swiss_round()` generates the next round after
  the previous is complete. The `Bracket` accumulates rounds over time.
- **Tiebreakers**: implement Buchholz (sum of opponents' win counts) and truncated Buchholz
  (same but drop the lowest opponent score). Head-to-head as a secondary tiebreaker.
  `StatTiebreaker` for caller-defined stats.
- **No rematches**: every pairing method must avoid repeated pairings whenever a rematch-free round
  exists, and otherwise use the fewest possible (`pairing/matching.py`, an exact maximum matching).
  Write explicit tests for this invariant at 4, 8, 16, and 32 players.

### Pools → Bracket (a two-phase `Tournament`)

Pools are a grouped round-robin phase (`Phase(format="round_robin", groups=N)`) feeding an
elimination phase whose `Qualification` pulls `top_of_each_group("pools", k)`.

- **Pool assignment**: snake seeding. With 4 pools: seed 1→A, 2→B, 3→C, 4→D, 5→D, 6→C,
  7→B, 8→A, etc.
- **Keeping pool-mates apart** (`seeding/apart.py`): one elimination bracket starts from pure
  seeding, by finish and then pool. Each finishing place is then seated in turn, best first, to
  give the fewest pool-mates opening against each other, then the fewest expected meetings between
  pool-mates before the grand final, every match counted as even, then the least movement from
  pure seeding. Places are then seated again around each other, and pools trade seats, until
  nothing improves. Players trade seeds only with others who finished in the same place, on the
  same side of the bracket and with as many rounds to go. Byes are traded only if pool-mates would
  otherwise open against each other. Other formats, and phases with several brackets, rotate every
  second place by half the pools instead. TO can choose `seeding="rank"`/`"manual"` or reseed at
  the transition.
- **After a single Swiss** (`seat_by_record`): the players a bracket takes from one Swiss table are
  kept apart if they met there, a forfeit not counting as a meeting. The aims are the same, in the
  same order, but trades are between players with the same wins, losses and draws, on the same side
  of the bracket and with as many rounds to go. Every seating is tried where there are at most
  1,000, and otherwise two or three seats are traded at a time until nothing improves. A phase
  drawing on several sources, or with several brackets, does not do this.
- **Pool size**: if participants don't divide evenly, extras go to the earliest pools (pool A
  before pool B).
- **Advancement**: who advances is the *downstream* phase's `Qualification` (the consumer
  decides `k`), not a property of the pool phase. Until `draft_phase`, the bracket is empty;
  `draft_phase` builds it DRAFT, `publish_phase` locks it in.
- **Pool tiebreakers**: pools use the same tiebreaker system as round robin. Players it leaves
  level across the cut are never separated silently: `draft_phase` raises `CutoffTieError`.
- **Pool by pool**: `early=True` lays the bracket out before every pool is done, and `fill_phase`
  seats qualifiers as they are known. The result is the bracket waiting would have built, except
  with places compared across pools: those are laid out without knowing which pool they come from,
  and shared out among their own seats, in the same way, once they are known.

### Gauntlet

- **Single-sided gauntlet**: completely linear chain. NOT a tree.
  - Match 1: seed N vs seed N-1
  - Match K: winner of match K-1 vs seed (N-K)
  - Final: last remaining challenger vs seed 1
  - Seed 1 plays exactly 1 match regardless of field size.
  - Seed 1 has a `next_winner_match_id` pointing to no prior match — they enter at the final.
  - Data model: use `round_number` to represent position in the chain. Each round has exactly
    one match.

- **Dual-sided gauntlet**: seeds 1 and 2 are seated at the two semifinals; everyone below
  climbs a two-ladder "staircase".
  - Two seeds are seated at every level (the two best not yet placed), each facing a challenger
    climbing from the level below; their winners are the next level's challengers. This keeps
    exactly two games per round at every field size — it never widens into a regular
    sub-bracket (which would mean 4+ first-round games once the lower field passes ~8 players).
  - An odd field gives the two lowest seeds a play-in so the bottom level still has exactly two
    challengers.

- **Opponent choice** (if `opponent_choice=True`):
  - When `choice_scope='round'`: after each round, the higher seed may choose which opponent
    they face from among those who have advanced. Return a `ChoicePending` match status
    variant. Caller must invoke `report_choice()` before the match becomes READY.
  - When `choice_scope='semifinals'`: only the semifinal-stage opponents can be chosen.
  - This means some matches are not determined at generation time. The bracket has
    `PENDING_CHOICE` match slots. These cannot be unwound until the choice is made.

---

## Reseeding

Reseeding is supported in the following contexts:

1. **Pre-tournament (DRAFT state)**: full reseed of participant order at any time.
2. **Pools → bracket transition**: TO can manually override the snake-seed result before
   the elimination bracket is published.
3. **Mid-double-elim** (advanced, optional): reseeding at a defined round boundary in the
   winners bracket. This is complex — only support it if the bracket has not yet produced
   any results in the affected round. Raises `ReseedError` if reseeding would conflict with
   completed matches.

---

## Unwind / Result Correction

When `unwind_result(bracket, match_id)` is called:

1. The match's result is cleared. `winner_id`, `loser_id`, `advancement_type` set to `None`.
   Status set back to `READY`.
2. The library walks forward through `next_winner_match_id` and `next_loser_match_id` chains.
3. Every downstream match that had a participant placed by the unwound result is also cleared
   back to `PENDING` or `READY` as appropriate.
4. For every match cleared, its `metadata` dict is included in the returned `UnwindSignal`
   list. This allows the caller to know exactly which game records need to be scrubbed.
5. If a downstream match was itself already reported, its result is also unwound (cascading).
   The full cascade is returned in the `UnwindSignal` list.
6. The grand final reset match (if activated by the unwound result) is deactivated and set
   back to `PENDING`.

```python
@dataclass
class UnwindSignal:
    match_id: int
    metadata: dict[str, Any]    # Contains whatever the caller attached (e.g., game_id)
```

---

## Bye / Forfeit / Walkover Distinction

These are tracked separately via `AdvancementType` on each `Match`:

| Type | Meaning | Counts as win? |
|---|---|---|
| `RESULT` | Normal match played | Yes |
| `BYE` | No opponent existed at generation time | Swiss: yes (full-point bye, no opponent recorded). Other formats: no (structural). |
| `FORFEIT` | Opponent no-showed or withdrew mid-match | Yes (win by forfeit) |
| `WALKOVER` | Opponent disqualified | Yes (win by walkover) |
| `DOUBLE_FORFEIT` | Neither side turned up | No: a loss for both. In an elimination both are out and the next opponent has a bye. |

`Standing.advancement_type_counts` tracks how many of each type a participant has received.
Callers decide how to display or weight these — the library never hides them.

---

## Round Naming

`naming/round_names.py` generates human-readable names based on matches remaining.

Rules:
- Last match: `"Grand Final"` (or `"Final"` for single-sided gauntlet)
- Second to last in winners: `"Winners Semifinals"` / `"Losers Finals"` etc.
- Near-end rounds get named: `"Grand Final Reset"`, `"Losers Finals"`,
  `"Winners Finals"`, `"Semifinals"`, `"Quarterfinals"`
- Earlier rounds: `"Winners Round 1"`, `"Losers Round 3"`, `"Round 2"`, etc.
- Swiss rounds: `"Round 1"`, `"Round 2"`, ..., `"Final Round"`
- Pool rounds: `"Pool A — Round 1"`, etc.

---

## Best-of Configuration

- Default is BO1 (each match is decided by a single game).
- `set_best_of(bracket, best_of=3)` sets all matches to BO3.
- `round_overrides={5: 5, 6: 5}` sets specific rounds to BO5 (e.g., semis and finals).
- Match-level `best_of` always takes precedence over round-level, which takes precedence
  over bracket-level.
- The library tracks `best_of` on the `Match` but does **not** track individual game scores
  within a match. That is the caller's responsibility (via `metadata`). The library only
  knows the final winner of a match.

---

## Placement Calculation

Final placements are computed from bracket structure by `get_placements()`:

- **Single elim**: placement by elimination round. Losing in round R gives a placement band.
  - Loser of final: 2nd
  - Losers of semis: 3rd/4th
  - Losers of quarters: 5th–8th, etc.
- **Double elim**: losers bracket elimination determines placement band. Loser of grand
  final (or grand final reset if it occurs) is 2nd regardless of bracket side.
- **Round robin / Swiss**: rank by final standings position.
- **Consolation matches** (if enabled): 3rd place match loser is 4th, winner is 3rd.
  5th/7th place matches follow the same logic.

---

## Serialization

All `Bracket` instances must round-trip cleanly to and from JSON with no data loss.
`bracket_to_dict()` / `bracket_from_dict()` handle nested dataclass serialization.
`Enum` values are serialized as their `.value` string. `Any`-typed IDs are preserved as-is.

Every payload is stamped with `schema_version` (`SCHEMA_VERSION`, currently `1`). The caller owns
persistence and therefore inherits every change to this shape, so: bump it whenever a change
would make an older stored payload load *wrong* (a renamed/removed key, or a changed meaning),
never for a purely additive key. A payload stamped *newer* than this library raises
`ValidationError`; an unstamped payload predates versioning and is read as v1.

Write explicit round-trip tests for every format in `test_serialization.py`.

---

## Testing Strategy

### General Rules

- Every public function has at least one happy-path test and one edge-case test.
- All bracket generation functions are tested at: 2, 3, 4, 5, 8, 16, and 32 participants.
- Use `pytest.fixture` for common participant lists in `conftest.py`.
- Use `hypothesis` for property-based tests on pairing algorithms and seeding.
- Port tests from `brackets-manager.js` test suite, translating JS to pytest.
  Comment each ported test with `# Ported from brackets-manager.js test/<file>.spec.js`.

### Format Tests (`tests/formats/`)

Each format test file must cover:
- Correct number of matches generated (single elim: `2^ceil(log2(n)) - 1`, etc.)
- Correct number of rounds
- All BYEs placed correctly (top seeds receive byes)
- `get_ready_matches()` returns correct matches at each stage
- `is_complete()` returns `False` mid-tournament, `True` at end
- `get_winner()` returns correct participant
- Full tournament simulation (report all results, verify placements)

### Double Elimination Specific

- Verify loser drop positions are bracket-optimized (no immediate rematches in losers R1)
- Grand final reset activates when losers finalist wins first set
- Grand final reset is skipped when winners finalist wins first set
- Placement bands computed correctly for 8 and 16 player brackets
- `get_ready_matches()` works correctly at all stages (this was a known bug in brackets-manager.js)

### Swiss Specific

- No rematches across all rounds at 4, 8, 16, 32 players (invariant test)
- Dutch pairing output matches FIDE handbook example pairings where provided
- Odd player bye rotates correctly — same player never gets two byes
- `recommend_swiss_rounds(n)` returns `ceil(log2(n))` for all n 2–256
- Buchholz scores computed correctly against hand-verified examples

### Pairing Tests (`tests/pairing/`)

- Test Dutch pairing against the specific examples in FIDE C.04 handbook.
  Comment these tests with: `# Source: FIDE Handbook C.04.3, Example N`
- Test Monrad pairing for correctness at 4, 8, 16 players
- Both methods: verify no rematches, verify pairing by score groups

### Unwind Tests (`tests/test_unwind.py`)

- Unwind a result with no downstream matches
- Unwind a result that has one downstream match (not yet played)
- Unwind a result that has one downstream match (already played) — cascade
- Unwind a result that cascades 3 levels deep
- Verify `UnwindSignal` list contains correct metadata from all cleared matches
- Verify bracket is in valid playable state after unwind

### Serialization Tests (`tests/test_serialization.py`)

- Round-trip every format at 8 participants: `bracket == bracket_from_dict(bracket_to_dict(bracket))`
- Round-trip mid-tournament (some results reported)
- Round-trip completed tournament
- Verify `Any`-typed IDs survive serialization for `int`, `str`, and `uuid.UUID`

### Property-Based Tests (hypothesis)

In `conftest.py`, define hypothesis strategies for generating valid participant lists.
Use them in:
- `test_seeding.py`: top seed always placed at position 1 in bracket
- `test_single_elim.py`: match count always `2^ceil(log2(n)) - 1`
- `test_double_elim.py`: every non-bye participant plays at least 2 matches before elimination
- `test_swiss.py`: no repeated pairings across any tournament simulation

---

## Coding Standards

- **Python version**: 3.10 minimum. Use `match` statements, `X | Y` union types.
- **`from __future__ import annotations`** in every file.
- **`__all__`** defined in every `__init__.py`. Only export what is intentionally public.
- **No global state**. All functions are pure (input → output, no side effects).
- **Docstrings**: one-line summary on all public functions. No multi-paragraph docstrings.
  Parameters are self-documenting via type hints.
- **Comments**: only when the WHY is non-obvious (a specific FIDE rule, a non-intuitive
  algorithm step, a ported test source). Never describe what the code does.
- **Error handling**: raise specific exceptions from `errors.py`:
  - `BracketStateError` — operation not valid in current bracket state
  - `MatchNotFoundError` — match_id not in bracket
  - `ParticipantNotFoundError` — participant_id not in match
  - `InvalidResultError` — winner_id not a participant in the match
  - `ReseedError` — reseeding conflict with completed matches
  - `SwissRoundIncompleteError` — `advance_swiss_round()` called before current round done
- **`pyproject.toml`**: use `[project]` table, not `setup.py`. Dev dependencies under
  `[project.optional-dependencies]`. Configure `mypy` in strict mode and `ruff` in
  `[tool.ruff]`.

---

## License

`LICENSE` must contain two MIT copyright notices:

```
MIT License

Copyright (c) [year] [ProjectRio authors]

Copyright (c) 2020 Corentin Girard (brackets-manager.js)
https://github.com/Drarig29/brackets-manager.js

Permission is hereby granted...
```
