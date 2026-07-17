# pybracket — agent guide

Storage-agnostic, game-agnostic Python library for running tournaments: bracket generation,
result reporting/unwinding, standings, multi-stage tournaments, and leagues. Pure dataclasses,
no runtime dependencies, immutable-ish (operations return a *new* `Bracket`).

See [README.md](README.md) for user-facing usage and [SPEC.md](SPEC.md) for the full spec.

## Commands

The repo uses a local `.venv` (Python 3.10+). Dev install: `pip install -e ".[dev]"`.

- Tests: `python -m pytest`
- Lint: `python -m ruff check pybracket/ tests/`
- Types: `python -m mypy pybracket/` — `--strict`; `files = ["pybracket"]` in pyproject

All three must stay green. Tests live under `tests/`.

## Architecture

Roughly bottom-up:

- **Models** (`pybracket/models/`) — plain dataclasses: `Bracket`, `Match`, `Game`,
  `Participant`, `Round`, `Standing`, `PointsSystem`, `CrossDivision`, and the multi-stage
  `Tournament`/`Phase`/`SlotRef`/`Qualification`. Enums in `models/enums.py`.
- **Formats** (`pybracket/formats/`) — `generate_*` builders producing a fully-scheduled
  `Bracket`: single/double elim, round-robin, Swiss, gauntlet, and **league**.
- **Advancement** (`pybracket/advancement/engine.py`) — the result engine: `report_result`,
  `report_game` (per-game best-of series), `report_draw`, `unwind_result`/`unwind_game`, bye
  resolution, status recomputation. `placement.py` computes final placements.
- **Tiebreakers** (`pybracket/tiebreakers/`) — `StandingsContext` accumulates records/stats;
  `get_standings` ranks by a caller-owned chain: `AccumulatedTiebreaker` scalars (for/against/
  diff/count/avg over wins/games/draws/points/caller stats) then relational `HeadToHead`/
  `MiniLeague` as terminal cohort reorders.
- **Multi-stage** (`pybracket/tournament.py`) — chains phases of heterogeneous formats with
  `SlotRef`/`Qualification` wiring (season → playoffs, pools → bracket, …).
- **operations.py** — `reseed`, `set_best_of`, `publish_bracket`, and the league `with_*`
  transforms.

Supporting: `seeding/` (snake pools, byes), `naming/` (round names), `utils/` (serialization,
validation, math). `reference-brackets-manager/` is a vendored reference implementation — read
for logic, do not modify.

## Invariants (do not break)

- **Storage-agnostic** — never touches a DB; the caller owns persistence.
- **Game-agnostic: the library names no stat.** Callers own stat names (`"runs"`), aggregations,
  and tiebreaker priority order; the library owns the arithmetic and a few built-in derived
  inputs (wins, games_won/lost, draws, points).
- **Immutable-ish** — `report_*` / `unwind_*` / transforms return a *new* `Bracket`.
- **The ranking engine never reads `Match`/`Game` metadata.** Metadata is caller scratch
  (including the league schedule: `matchweek`/`home_id`/`away_id`/`division`). The blessed
  channels the engine *does* read are `Match.stats` / `Game.stats` and `AdvancementType` — a
  draw is a real result (`AdvancementType.DRAW`), not metadata.
- A league with divisions is **one bracket with division labels** (not separate per-group
  brackets), so cross-division games can span divisions; per-division tables filter that bracket.
- **Swiss pairings are not repaired silently.** Later Swiss rounds are paired *from standings*,
  which no next-match pointer links back to, so an unwind cannot cascade into them. Correcting a
  paired-past Swiss result raises unless the caller supplies a `SwissEditPolicy`.
- **Every bracket carries an append-only history** (`Bracket.events`) — one event per public
  operation call, never one per match touched. Who/when/why are the caller's, passed as an
  `Audit`; the library has no clock and never invents a timestamp, so operations stay pure and a
  season that already happened can still be recorded. **The trap: transforms regenerate rather
  than mutate** — `_rebuild_league` and `reseed` call `generate_*`, which returns a *fresh*
  bracket with an empty history — so every regenerate path must call `carry_history`. Nothing in
  the code will remind you; `tests/test_audit_log.py` will.
- **`Tournament.events` is a second, separate log** for phase-level acts, at a coarser grain: the
  tournament records the decision (`edit_phase_result`), the phase's bracket records the work
  (`unwind_result`, `report_result`). "One event per operation call" is *per log*. A phase
  bracket's origin is always `phase_build`, never a `generate_*` — nobody called
  `generate_double_elim`; the tournament built the phase (`_stamp_origin`).
- **A public op built out of other public ops must not record theirs** (same log). Call the
  non-recording internal instead: `_report_result_unrecorded`, `_advance_round_unrecorded`,
  `_unwind_result_unguarded`. This is what keeps `edit_swiss_result` one event carrying its
  `SwissEditPolicy`, rather than a bare `report_result` plus an `advance_swiss_round` nobody called.
- **Withdrawal is a flag plus materialized matches, and nothing else.** `Participant.withdrawn`
  is a blessed channel (forward-looking state — "do not pair this player in round 5" is a fact
  about a round that does not exist yet, so no `Match` can carry it), but it *only* stops future
  pairings. Everything the `WithdrawalPolicy` decided is written into the matches, so standings
  keep re-deriving from the board and no ranking code learns a new input. **The trap: three
  places rebuild a `Participant` field by field** — `_reseed` (tournament.py), `_reseed_rebuild`
  (operations.py), `_participant_from_dict` — and each silently drops a field nobody named.
  `tests/test_withdrawal.py` pins all three.
- **Serialized payloads are versioned.** `bracket_to_dict` / `tournament_to_dict` stamp
  `schema_version` (`utils/serialization.py`). Bump `SCHEMA_VERSION` whenever a change would make
  an older stored payload load *wrong* — a renamed or removed key, or a changed meaning — and not
  for a purely additive key. An absent stamp means a pre-versioning payload (== v1); a *newer*
  stamp raises rather than silently misreading. The caller owns persistence, so they inherit
  every change to this shape: it is not ours to break quietly.

## Non-goals (deliberate; don't "fix" these)

- **Matches are 1v1.** `Match` has `participant1_id`/`participant2_id` — no free-for-all, racing,
  or battle-royale. (The stat channel is already per-id and would generalize; the match model is
  the boundary.)
- **No scheduling.** No wall-clock times, dates, venues, or stations. `matchweek` is an ordinal,
  not a calendar. Times/venues are caller scratch in `Match.metadata`.
- **No constraint solving.** Home/away balancing is best-effort. Hard constraints (no 3
  consecutive home games, derby spacing, venue availability) are the caller's — hand the result
  to `generate_league(..., fixtures=...)`. See LEAGUES_DESIGN.md §13.
- **No record carry-over between phases.** Phases are seed-only; sum `phase_results` for a
  tournament total. See MULTISTAGE_DESIGN.md §15.

## Design docs

Deep specs, kept separate from this file — each states its own status; update it if behavior
changes. The first four are implemented; the last two are **proposed, and not built**:

- [SCORING_DESIGN.md](SCORING_DESIGN.md) — per-game series, stat accumulation, the tiebreaker
  chain, draws + points. Library-wide (every format).
- [SWISS_EDIT_DESIGN.md](SWISS_EDIT_DESIGN.md) — correcting a Swiss result once a later round is
  paired: why the cascade can't reach it, and the caller-owned `SwissEditPolicy`.
- [LEAGUES_DESIGN.md](LEAGUES_DESIGN.md) — `league` format, divisions, cross-division play,
  schedule-in-metadata, TO-supplied `fixtures=`, `with_*` transforms.
- [MULTISTAGE_DESIGN.md](MULTISTAGE_DESIGN.md) — Tournament/Phase engine, qualification wiring.
- [AUDIT_LOG_DESIGN.md](AUDIT_LOG_DESIGN.md) — *partially implemented.* Append-only history on
  every bracket and tournament, one event per operation call. Who/when/why ride along in a
  caller-supplied `Audit`: the library never calls a clock (it could not then record a season that
  already happened) and treats the actor id as opaque — no roles, no permissions. `reinstate` and
  `EXPUNGE`'s snapshot are unbuilt; everything else records.
- [WITHDRAWAL_DESIGN.md](WITHDRAWAL_DESIGN.md) — *partially implemented.* `Participant.withdrawn`,
  `FORFEIT_REMAINING`/`VOID_REMAINING`, `withdrawal_impact`, `reinstate`, and tournament-level
  `withdraw_participant` + skip-and-promote are built; the Swiss re-pairing bug they existed to
  fix is gone. `EXPUNGE` is not built, and Swiss `reinstate` raises once a later round is paired.

## Conventions

- Match the surrounding code; keep mypy `--strict` and ruff clean.
- Branch before committing on `main`; conventional-style commit subjects.
</content>
