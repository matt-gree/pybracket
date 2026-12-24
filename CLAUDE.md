# pybracket — agent guide

Storage-agnostic, game-agnostic Python library for running tournaments: bracket generation,
result reporting/unwinding, standings, multi-stage tournaments, and leagues. Pure dataclasses,
no runtime dependencies, immutable-ish (operations return a *new* `Bracket`).

See [README.md](README.md) for user-facing usage and [SPEC.md](SPEC.md) for the full spec.

## Commands

The repo uses a local `.venv` (Python 3.10+). Dev install: `pip install -e ".[dev]"`.

- Tests: `python -m pytest`
- Lint: `python -m ruff check pybracket/ tests/ benchmarks/ examples/`
- Types: `python -m mypy pybracket/` — `--strict`; `files = ["pybracket"]` in pyproject

- Speed: `python -m benchmarks.bench` (about a minute); `--json F` saves the numbers to compare

Tests, lint and types must stay green. Tests live under `tests/`, which also runs `examples/` and
the README quickstart.

## Architecture

Roughly bottom-up:

- **Models** (`pybracket/models/`) — plain dataclasses: `Bracket`, `Match`, `Game`,
  `Participant`, `Round`, `Standing`, `PointsSystem`, `CrossDivision`, and the multi-stage
  `Tournament`/`Phase`/`SlotRef`/`Qualification`, and `Series` (best-of, play-all, planned
  games). Enums in `models/enums.py`. Each model has its own `__deepcopy__` (`models/_copy.py`).
- **Formats** (`pybracket/formats/`) — `generate_*` builders producing a fully-scheduled
  `Bracket`: single/double elim, round-robin, Swiss, gauntlet, and **league**
  (`league_transforms.py` has its `with_*` options, `league_changes.py` its mid-season changes, and
  `scheduling/` works out who plays whom, when and where). `registry.py` is **the one table of formats**:
  `generate` by name, a phase's `config`, and the rebuilds behind `reseed` all build through it.
  Options come from the generators' signatures, so a new parameter needs no second listing, but
  its stored `config` key must either match its name or be in `_CONFIG_TO_ARGUMENT`.
- **Advancement** (`pybracket/advancement/engine.py`) — the result engine: `report_result`,
  `report_results` (a batch), `report_game` (per-game best-of series), `report_draw`,
  `edit_result`/`edit_game` (a correction that keeps the winner touches one match),
  `end_series`/`resume_series`, `unwind_result`/`unwind_game`, bye
  resolution, status recomputation. `open_for_play` is how any bracket goes live. `queries.py`
  answers questions about a board; `placement.py` computes final placements.
- **Tiebreakers** (`pybracket/tiebreakers/`) — `StandingsContext` accumulates records/stats;
  `get_standings` ranks by a caller-owned chain: `AccumulatedTiebreaker` scalars (for/against/
  diff/count/avg over wins/games/draws/points/caller stats) and relational `HeadToHead`/
  `MiniLeague`, applied strictly in the caller's order, each to the players still level.
- **Multi-stage** (`pybracket/tournament/`) — chains phases of heterogeneous formats with
  `SlotRef`/`Qualification` wiring (season → playoffs, pools → bracket, …). `wiring.py`: the
  constructors. `qualifying.py`: which seat each finisher takes, ties at the cut. `phases.py`:
  building, draft → publish, `fill_phase`. `ties.py`: settling ties. `entries.py`: late entry to a
  phase. `corrections.py`: edits and
  withdrawals once a later phase may depend on them. `ending.py`: phases and events that stop
  early. `placements.py`: one ranking for the event.
- **operations.py** — who is in a bracket: `reseed`, `with_participants` (reshape the field
  pre-play, any format), `add_participant` (late entry; a table's scheduling is
  `formats/late_entry.py`, an elimination's takes an open bye), `set_tiebreakers`, `adjust_points`, `rename_participant`, `publish_bracket`.
- **tiebreak.py** — `play_tiebreak` / `cancel_tiebreak`: extra matches that only order a tie.
- **series.py** — `set_best_of`, and `carry_series`, which keeps it when a bracket is rebuilt.
- **ending.py** — `end_bracket` / `resume_bracket`, for a bracket that won't be finished,
  and `SettlePolicy` for ranking an uneven table. `tiebreakers/standings.py` applies the policy.
- **play.py**, **render.py** — `play_out` (a whole event in one call) and the text drawing behind
  `print(bracket)`. When you debug a bracket, print it.
- **invariants.py** — `check_invariants` / `bracket_violations`: the structural checks a caller
  runs before storing a bracket. `tests/test_invariants.py` runs random command sequences on every
  format against them.
- **rows.py** — `match_rows`, the flat view callers build tables from. Its columns are a contract:
  add to the end, never rename or remove.
- **changes.py** — `bracket_changes` / `tournament_changes`: what an operation changed, by
  comparing the two versions (so no op reports its own writes, and none can forget to). The rows a
  database caller upserts, deletes and pushes, plus the new events.

Supporting: `seeding/` (snake pools, byes), `naming/` (round names), `utils/` (serialization,
validation, math). `reference-brackets-manager/` is a vendored reference implementation — read
for logic, do not modify.

## Invariants (do not break)

- **Storage-agnostic** — never touches a DB; the caller owns persistence.
- **Game-agnostic: the library names no stat.** Callers own stat names (`"runs"`), aggregations,
  and tiebreaker priority order; the library owns the arithmetic and a few built-in derived
  inputs (wins, games_won/lost, draws, points).
- **Immutable-ish** — `report_*` / `unwind_*` / transforms return a *new* `Bracket`. Every op
  starts with `copy.deepcopy`, which runs each model's own `__deepcopy__`. **The trap: a new
  mutable field on a model must be copied there**, or old and new brackets share it. Nothing in
  the code will remind you; `tests/test_copy.py` walks both object graphs and will. `Event`s are
  shared between versions on purpose: frozen, and never mutated once appended.
- **The ranking engine never reads `Match`/`Game` metadata.** Metadata is caller scratch
  (including the league schedule: `home_id`/`away_id`/`division`). The blessed
  channels the engine *does* read are `Match.stats` / `Game.stats`, `decided_in` and `AdvancementType` — a
  draw is a real result (`AdvancementType.DRAW`), not metadata.
- A league with divisions is **one bracket with division labels** (not separate per-group
  brackets), so cross-division games can span divisions; per-division tables filter that bracket.
- **Swiss pairings are not repaired silently.** Later Swiss rounds are paired *from standings*,
  which no next-match pointer links back to, so an unwind cannot cascade into them. Anything that
  moves a paired-past Swiss result raises unless the caller supplies a `SwissEditPolicy` — both
  `edit_swiss_result` and `reinstate(..., swiss_policy=)`. Reinstating differs from an edit in two
  ways that any third caller will also hit: the match comes back *unplayed*, so nothing can be
  paired from it until the organizer replays it (`_repair_up_to` stops at an incomplete frontier
  by design), and `SWAP` is meaningless without a new winner to trade paths for.
- **Every bracket carries an append-only history** (`Bracket.events`) — one event per public
  operation call, never one per match touched. Who/when/why are the caller's, passed as an
  `Audit`; the library has no clock and never invents a timestamp, so operations stay pure and a
  season that already happened can still be recorded. **The trap: transforms regenerate rather
  than mutate** — `_rebuild_league` and `reseed` call `generate_*`, which returns a *fresh*
  bracket with an empty history — so every regenerate path must call `carry_history`. Nothing in
  the code will remind you; `tests/test_audit_log.py` will.
- **`Tournament.events` is a second, separate log** for phase-level acts, at a coarser grain: the
  tournament records the decision (`edit_phase_result`), the phase's bracket records the work
  (`edit_result`). "One event per operation call" is *per log*. A phase
  bracket's origin is always `phase_build`, never a `generate_*` — nobody called
  `generate_double_elim`; the tournament built the phase (`_stamp_origin`).
- **A public op built out of other public ops must not record theirs** (same log). Call the
  non-recording internal instead: `report_result_unrecorded`, `_advance_round_unrecorded`,
  `unwind_result_unguarded`. This is what keeps `edit_swiss_result` one event carrying its
  `SwissEditPolicy`, rather than a bare `report_result` plus an `advance_swiss_round` nobody called.
- **Withdrawal writes to the board, never to the ranking engine.** `Participant.withdrawn` is a
  blessed channel (forward-looking state — "do not pair this player in round 5" is a fact about a
  round that does not exist yet, so no `Match` can carry it), but it *only* stops future pairings.
  Everything a `WithdrawalPolicy` decides is materialized: `FORFEIT_REMAINING`/`VOID_REMAINING`
  settle the unplayed matches, and `EXPUNGE` removes the participant and *all* their matches from
  the bracket outright. So standings keep re-deriving from the board and no ranking code learns a
  new input — which is exactly why `EXPUNGE` removes rather than marks. `get_standings` builds a
  row per id in `bracket.participants`, so a marked-but-present participant could only be dropped
  from the table by teaching the ranker about withdrawal. Gone is gone instead.
  `substitute` is the same discipline: it re-points the leaver's *unresolved* matches to the
  newcomer and marks the leaver withdrawn — records split at the handoff, both identities on the
  table, the ranker never learns "substitution". It is not a withdrawal (no matches settled by
  policy, so `reinstate` refuses); substituting a withdrawn participant's own id back *in*
  reactivates them instead of duplicating. The rival convention — the stand-in *inherits* the
  record — is continuity, served by NOT substituting: an id names an entry, not a person, so the
  new player takes over the entry's matches and its run stays live; `rename_participant`
  (operations.py) is the audited bookkeeping. Records never transfer between ids.
  **The trap: three places rebuild a `Participant` field by field** — `_reseed` (tournament/phases.py),
  `_reseed_rebuild` (operations.py), `_participant_from_dict` — and each silently drops a field
  nobody named. `tests/test_withdrawal.py` pins all three.
- **`EXPUNGE` is league/round-robin only, and its event carries a snapshot.** Those two formats
  have no next-match pointers, so nothing was ever resolved from the results being erased — which
  is the whole reason the scope is what it is, and why no unwind pass is needed before deleting.
  Removal means *everywhere the board names them*: participants, matches, rounds, **and the
  division roster in `config["divisions"]`** (every division read-model resolves ids through it).
  The snapshot records the division index; reinstate restores membership and re-sorts by seed.
  The snapshot is what `reinstate` restores from (the board keeps nothing to recompute), and it is
  *serialized*, not deep-copied: the caller owns persistence, so undo must survive a save. **The
  trap: `_coerce_bracket_stat_ids` walks `bracket.matches` on load, never `bracket.events`** — so
  anything parking board state in an event must re-coerce stat ids itself or restore string keys.
- **An operation copies the board once.** One made of many steps (a withdrawal's forfeits, a batch
  of results) builds one `Edit` (`advancement/engine.py`) on its copy, calls `report`/`unwind` per
  step, then `finish`. Never loop over a function that returns a new bracket: a 64-player round
  robin withdrawal took 360 ms that way and takes 3 ms now. `finish` also runs the gauntlet's
  opponent-choice hooks, which recomputing statuses alone would skip.
- **`seq`, not `len(events)`, numbers the history.** A board can be saved without its history
  (`include_events=False`) and loaded with some of it or none, so `bracket.events` may be partial.
  `record` numbers from `seq`; anything that reads the history must expect gaps. Only `reinstate`
  reads it today, and it asks for the `withdraw`/`reinstate` entries when they are missing.
- **Enums are accepted as their string values** at every public boundary, through
  `Enum.coerce`, which raises naming the choices. Without it a wrong string is silently treated as
  the default. New public functions taking an enum must call it.
- **`game_plan` starts with the modes played**, in the order played; `modes_left` is the rest. So
  remove games only through `drop_games` (engine.py), which puts their modes back in planned order.
- **An ended bracket is closed.** `config["ended"]` holds what `resume_bracket` needs to put the
  board back exactly, which only works if nothing moved in between. So every operation that plays on
  or changes an outcome calls `guard_ended` (engine.py), and a new one must too.
  `tests/test_ending.py` lists them.
- **Seats never move.** A phase opened with `early=True` holds placeholders (negative ids, listed in
  `config["awaiting"]`) that `fill_phase` swaps for players. Layout and seeding may depend on which
  *place* a seat stands for, never on who holds it, or early and late builds would differ. A match
  with a placeholder in it is never `READY`. See MULTISTAGE_DESIGN.md §18.
- **`winner_id is None` on a completed match is a draw or a double forfeit.** Check
  `advancement_type`. A double forfeit sends nobody on, so it changes the occupant counts that
  decide byes: `Edit` recomputes them in `forfeit_both` and `reopen`, and so must anything new.
- **Tiebreak matches (`Match.tiebreak_set`) count towards no total.** Code that adds up a table's
  matches has to skip them.
- **Errors carry a `code` and a `kind`** (`not_found`/`conflict`/`invalid`/`internal`). A new
  error class needs both, and a unique code; `tests/test_storage_contract.py` checks. The library
  never names an HTTP status.
- **Serialized payloads are versioned.** `bracket_to_dict` / `tournament_to_dict` stamp
  `schema_version` (`utils/serialization.py`). Bump `SCHEMA_VERSION` whenever a change would make
  an older stored payload load *wrong* — a renamed or removed key, or a changed meaning — and not
  for a purely additive key. An absent stamp means a pre-versioning payload (== v1); a *newer*
  stamp raises rather than silently misreading. The caller owns persistence, so they inherit
  every change to this shape: it is not ours to break quietly. `tests/fixtures/v<N>/` holds a
  stored payload per format; they must load, and while `N` is current, re-save byte-for-byte
  (3 stays 3, never 3.0). Regenerate them (`python -m tests.fixtures.make_golden`) only for an
  additive change; on a bump, keep the old directory for the migration to read.

## Non-goals (deliberate; don't "fix" these)

- **Matches are 1v1.** `Match` has `participant1_id`/`participant2_id` — no free-for-all, racing,
  or battle-royale. (The stat channel is already per-id and would generalize; the match model is
  the boundary.)
- **No clock.** No wall-clock times, dates, venues, or stations. A league's rounds are numbers with a
  label ("Week 3"), not a calendar. Times/venues are caller scratch in `Match.metadata`.
- **League constraints stop at who meets and in which round.** `Matchups` and `Calendar` cover those
  (rounds a team can't play, breaks, fixed matches, rematch gaps). Venue availability, travel and
  dates are the caller's: hand the result to `generate_league(..., fixtures=...)`. See
  LEAGUES_DESIGN.md §6 and §13.
- **No record carry-over between phases.** Phases are seed-only; sum `phase_results` for a
  tournament total. See MULTISTAGE_DESIGN.md §15. `"spring+fall"` reads one table off two phases (§4)
  and still carries nothing over.

## Design docs

Deep specs, kept separate from this file — each states its own status; update it if behavior
changes. All six are implemented; each names anything it left deliberately unbuilt:

- [SCORING_DESIGN.md](SCORING_DESIGN.md) — per-game series, stat accumulation, the tiebreaker
  chain, draws + points. Library-wide (every format).
- [SWISS_EDIT_DESIGN.md](SWISS_EDIT_DESIGN.md) — correcting a Swiss result once a later round is
  paired: why the cascade can't reach it, and the caller-owned `SwissEditPolicy`.
- [LEAGUES_DESIGN.md](LEAGUES_DESIGN.md) — `league` format, divisions, cross-division play,
  schedule-in-metadata, TO-supplied `fixtures=`, `with_*` transforms.
- [MULTISTAGE_DESIGN.md](MULTISTAGE_DESIGN.md) — Tournament/Phase engine, qualification wiring.
- [AUDIT_LOG_DESIGN.md](AUDIT_LOG_DESIGN.md) — Append-only history on every bracket and tournament,
  one event per operation call. Who/when/why ride along in a caller-supplied `Audit`: the library
  never calls a clock (it could not then record a season that already happened) and treats the
  actor id as opaque — no roles, no permissions. An event snapshots only what the engine cannot
  re-derive, which today is `EXPUNGE` and nothing else.
- [WITHDRAWAL_DESIGN.md](WITHDRAWAL_DESIGN.md) — *complete.* `Participant.withdrawn`, all three
  policies (`FORFEIT_REMAINING`/`VOID_REMAINING`/`EXPUNGE`), `withdrawal_impact`, `reinstate`
  (including into a paired-past Swiss event, via `swiss_policy=`), and tournament-level
  `withdraw_participant` + skip-and-promote, and `substitute` (a leaver's remaining schedule
  handed to a newcomer, identities kept separate); the Swiss re-pairing bug and the qualification
  leak they existed to fix are both gone.

## Conventions

- Match the surrounding code; keep mypy `--strict` and ruff clean.
- Branch before committing on `main`; conventional-style commit subjects.
</content>
