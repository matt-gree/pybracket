# Swiss result editing — design

**Status: implemented.**

Correcting a Swiss result that a later round was already paired from. Prompted by start.gg's
April 2026 patch, which added an explicit TO choice for exactly this case; pybracket previously
did the silent thing.

## The problem

Every other format in the library repairs itself. `report_result` advances a winner through
`next_winner_match_id`, and `unwind_result` walks the same pointers backwards, cascading into
whatever downstream matches had been resolved from the result being cleared. The damage a
correction does is *reachable*, so the engine can undo it.

Swiss has no such pointers. A Swiss match's influence is not "the winner walks into match 12";
it is "this result contributes to the standings, and the standings decide who plays whom next
round". `advance_swiss_round` reads `StandingsContext` at the moment it is called and emits a
round of pairings. Once emitted, those pairings are *frozen data* — nothing links them back to
the results that produced them.

So before this change:

```python
b, signals = pb.unwind_result(bracket, round_one_match)   # round 2 already paired
```

cleared the one match, recomputed standings, and returned. Round 2 kept pairings derived from
standings that no longer existed, and nothing in the returned value said so. The cascade did not
fail — it had nowhere to go. That is the bug: not a wrong answer, but a silent one.

## Why the library will not just fix it

The obvious repair — re-pair the later rounds — is not obviously right. If round 3 is underway,
re-pairing voids real games that real people played. Keeping the pairings preserves a published
schedule that the algorithm would no longer produce. Both are defensible, and which one is
correct depends on facts the library does not have: whether the schedule was printed, whether
those games were played under protest, how much the TO cares about Swiss purity versus not
telling eight people their match did not count.

This is the same line the library already draws elsewhere (see `CLAUDE.md`): the caller owns
stat names, tiebreaker priority, and points systems; the library owns the arithmetic. Pairing
repair is policy, so the caller owns it too. What the library owes is: (1) never do it silently,
and (2) make the consequences of each choice visible *before* the choice is made.

## The surface

```python
class SwissEditPolicy(Enum):
    KEEP                 # leave later rounds exactly as paired
    SWAP                 # trade the two entrants wherever they appear later
    REGENERATE           # void every later round, re-pair from corrected standings
    REGENERATE_UNPLAYED  # re-pair only the trailing rounds that have no results

swiss_edit_impact(bracket, match_id, new_winner_id=None) -> SwissEditImpact
unwind_swiss_result(bracket, match_id, policy)            -> (Bracket, [UnwindSignal])
unwind_swiss_game(bracket, match_id, policy)              -> (Bracket, [UnwindSignal])
edit_swiss_result(bracket, match_id, new_winner_id, policy, ...) -> (Bracket, [UnwindSignal])
```

`unwind_result` now **raises** for a Swiss match with later rounds paired, naming the remedy. It
stays available on the frontier round (where nothing later exists, so nothing can be stale) and
is untouched for every other format. The `Bracket` is not mutated by any of this — the edit
functions return a new one, as everything else in the library does.

`unwind_game` has the same blind spot and the same guard, but only for a **clinching** game:
popping it un-decides the match and so moves the standings. A mid-series pop decides nothing and
is always allowed — `unwind_swiss_game` ignores the policy in that case rather than pretending
to repair something.

`edit_phase_result` / `unwind_phase_result` / `edit_changes_advancement` take a matching
`swiss_policy=` and raise without it, since the tournament engine does not advance Swiss rounds
itself — the caller drives `advance_swiss_round` on the phase's bracket, so a Swiss phase really
can have later rounds on the board. `edit_changes_advancement` needs the *same* policy the real
edit will use: the policy decides what the later rounds become, and therefore who qualifies.

### The policies

**KEEP** — the correction lands in the standings; pairings do not move. The honest name for the
old behavior, now something the caller opts into.

**SWAP** — start.gg's middle option: the two entrants trade places wherever they appear later,
preserving the shape of the printed schedule. *This is a convenience, not a correction.* In
Swiss, reversing A-beat-B does not merely trade two names — it moves both between score groups,
and the pairing algorithm reshuffles the whole group. Swapping only A and B approximates
re-pairing only when nothing else moved. start.gg can offer this cheaply because their later
rounds are structural slots; pybracket generates each round from standings, so SWAP produces a
pairing set the library's own pairing functions would never emit. It is the "the printed
schedule matters more than Swiss correctness" escape hatch, and is documented as such.

Consequently SWAP can break Swiss invariants. Per the chosen policy it **warns rather than
refuses**: conflicts come back as signals (`swiss_edit: "conflict"` on sentinel match id `-1`)
carrying a human-readable detail. Two invariants are checked — a pair scheduled twice, and a
participant receiving two byes.

A swap into an *already played* later match would leave a `winner_id` who is no longer one of
the entrants. Those results are voided and signalled (`swiss_edit: "voided_by_swap"`) rather
than corrupted. Note that editing a **round-1** result can never create a rematch by swapping:
the pair has met nobody but each other, so relabelling them later collides with nothing. It
takes a round-2-or-later edit.

**REGENERATE** — void every later round and re-pair from the corrected standings. Discarded
results are signalled (`swiss_edit: "voided"`) with the match's own metadata, matching the
existing `UnwindSignal` convention, so the caller can notify.

It re-pairs only **as far as the surviving results allow**, and this is a property of Swiss, not
a shortcut: round N+1 cannot be paired until round N has been played. If the edit voids round 2's
results, the rebuilt round 2 must actually be replayed before round 3 can exist. `config["rounds"]`
is untouched — the plan is intact, the board is just shorter. When nothing later was played there
is no hole and the full frontier is restored immediately.

**REGENERATE_UNPLAYED** — the common real case, and the one start.gg does *not* offer: round 3 is
underway, fix round 2, don't void round 3's real games. Keeps later rounds whose games were
actually played and re-pairs only the trailing unplayed tail from standings that now include the
correction. The cut is "the last round with a real result"; a bye does not count as played
(it is structural, and regenerating reassigns it), so a trailing bye-only round is re-paired.
Collapses to `REGENERATE` when nothing later was played.

### `swiss_edit_impact`

A pure preview — no bracket is touched — so the choice can be an informed one:

| field | meaning |
| --- | --- |
| `round_number` | the round the edited match sits in |
| `later_rounds` | already-paired rounds after it (empty ⇒ `is_noop`, every policy equivalent) |
| `voided_by_regenerate` | match ids whose results `REGENERATE` would discard |
| `regenerate_unplayed_from` | first round `REGENERATE_UNPLAYED` re-pairs (`0` = none) |
| `pairings_would_change` | whether fresh pairings differ from what is on the board |
| `swap_conflicts` | rematches / duplicate byes `SWAP` would create |

It probes each policy against throwaway copies. This is load-bearing: `_apply_edit_policy` and
`_swap_entrants_after` both mutate what they are handed, and an early version ran the REGENERATE
probe on the shared bracket, which stripped the later rounds so the SWAP probe that followed
reported no conflicts at all — a preview that silently disagreed with the edit. Pinned by
`test_impact_swap_conflicts_agree_with_what_the_edit_reports`.

## Invariants

Whatever the policy:

- the correction itself always lands;
- no match ever reports a `winner_id` who is not one of its entrants;
- the bracket still serializes and round-trips, with every participant intact;
- the regenerating policies never schedule a rematch (that is the point of re-pairing).

Tests: `tests/formats/test_swiss_edit.py`.

## Not done

- **Draws.** `edit_swiss_result` takes a winner. Correcting a result *to* a draw goes through
  `report_draw`; the policy machinery is winner-shaped and would need a parallel entry point.
- **Signals from `edit_phase_result`.** It returns a `Tournament`, so `REGENERATE` at the phase
  level discards its voided-result signals. Call `edit_swiss_result` on the phase bracket
  directly if you need them.
- **`league` / `round_robin`** share Swiss's lack of next-match pointers, but their schedules are
  fixed up front rather than derived from standings, so a correction cannot invalidate a pairing.
  No policy needed — this is a Swiss-specific problem.
