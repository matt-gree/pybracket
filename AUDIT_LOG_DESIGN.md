# Audit log — design

**Status: proposed.** Nothing below is implemented.

An append-only record of what has happened to a bracket. Prompted by
[WITHDRAWAL_DESIGN.md](WITHDRAWAL_DESIGN.md), where reversing a withdrawal turned out to need
information the board does not carry.

It was briefly a non-goal in `CLAUDE.md` ("who-changed-what-when is the caller's to record, like
the rest of persistence"). That bullet was removed, because the reasoning had a hole: the caller
can only record what the library tells them, and it tells them almost nothing. `unwind_result`
emits signals; `report_result` emits nothing at all. Reconstructing a history would mean diffing
brackets.

## Two motivations, two very different sizes

Worth separating up front, because they are usually conflated and only one of them is forced.

1. **Reversibility.** `reinstate` needs to know which matches a withdrawal touched;
   `EXPUNGE` destroys results that reinstating must put back. This is *forced* — there is no
   other way to get it (see WITHDRAWAL_DESIGN.md, "Reinstate"). But it needs events for exactly
   **one operation**: `withdraw`.
2. **History.** "What happened to this bracket?" — for a UI timeline, for debugging, for a TO
   explaining an anomalous table. This wants events for *every* mutating operation, and nothing
   forces it.

Everything other than withdrawal already has an inverse: `unwind_result`, `unwind_game`, the
`SwissEditPolicy` family. So reversibility on its own would justify a very small feature.

**Recommendation: build the history, not just the withdrawal record.** Retrofitting the other
operations later means revisiting every one of them, and the marginal cost now is one line each.
But the two motivations should stay visibly distinct in the design, because they pull on different
things: history wants *breadth*, reversibility wants *depth* (undo data) on a few events.

## What the library cannot record

The name "audit log" promises who-changed-what-when. The library can only deliver the **what**.

- **There is no clock.** `datetime.now()` in `report_result` would make every operation
  non-deterministic and non-reproducible — the same inputs would stop producing the same bracket,
  which round-trip tests and the whole immutable-ish story depend on. "No wall-clock times" is
  already a stated non-goal for scheduling; it applies here for a stronger reason.
- **There is no identity.** The library has no idea who the actor is and no way to find out.

So: **the library records the what; the caller joins the who and when.** Every event carries a
monotonic `seq`, which is the join key — the caller stores `(bracket_id, seq, actor, timestamp)`
in their own store, exactly as they already store everything else. This is not a compromise; it is
the storage-agnostic invariant applied consistently.

`Event.metadata` is there for callers who would rather keep it inline. The library never reads it,
in the same sense that it never reads `Match.metadata`.

## The shape

```python
@dataclass(frozen=True)
class Event:
    seq: int                      # 1-based, monotonic within a bracket
    op: str                       # "report_result", "withdraw", "with_fixtures", ...
    target: Any                   # the match id / participant id the op names, or None
    data: dict[str, Any]          # op-specific: what changed, plus undo data where needed
    metadata: dict[str, Any]      # caller scratch (actor, timestamp, note); library never reads

@dataclass
class Bracket:
    ...
    events: list[Event] = field(default_factory=list)
```

`op` is a string, not an enum. An enum would have to be exhaustive at every version, and an old
reader hitting a new member raises on load — for a field whose whole purpose is to be read by
things that did not write it, a string is the forgiving choice.

## It is a history, not an undo stack

The obvious framing — "the log is an undo stack" — is wrong here, and the distinction decides the
design.

An undo stack is **LIFO**: undoing event 3 while 4 and 5 built on top of it is incoherent. But
reinstating is not LIFO. The real sequence is: withdraw a team in matchweek 12, play three more
matchweeks, then reinstate them on appeal. Nothing about that is "undo the last thing".

So the log is a **history whose entries carry enough to reverse themselves individually**, plus a
precondition check. `reinstate` finds the `withdraw` event for that participant, and:

- verifies each match it names is still exactly as the withdrawal left it;
- raises if one has been touched since, naming it, rather than clobbering;
- otherwise reverses just those.

That is sound without any LIFO constraint, and it fails loudly in the case a stack would silently
corrupt.

## How much undo data is actually needed

Less than expected, because the engine can recompute most of it:

| policy | what the event must store | why |
| --- | --- | --- |
| `FORFEIT_REMAINING` | match ids + policy | `unwind_result` already reverses a forfeit; `settle_initial` recomputes status |
| `VOID_REMAINING` | match ids + policy | `NOT_NEEDED` → `PENDING`, then `settle_initial` recomputes |
| `EXPUNGE` | match ids + **a snapshot** of each erased result | the winner/loser/advancement_type/games/stats are gone; nothing can recompute them |

So undo data is a list of ints in the common cases, and heavy only for `EXPUNGE` — which is rare,
and where the weight is the entire point.

This is worth stating as a rule: **an event stores a snapshot only of what the engine cannot
re-derive.** The library's existing habit is to re-derive standings from the matches rather than
cache them; the log should keep that habit rather than become a second source of truth for the
board.

## Which operations record

All mutating public operations: `report_result`, `report_game`, `report_draw`, `unwind_result`,
`unwind_game`, `edit_swiss_result` / `unwind_swiss_*`, `withdraw` / `reinstate`, `reseed`,
`publish_bracket`, `set_best_of`, and the league transforms (`with_home_away`, `with_points`,
`with_best_of`, `with_cross_division`, `with_fixtures`).

**The trap: most transforms regenerate rather than mutate.** `_rebuild_league` calls
`generate_league`, which returns a *fresh* `Bracket` with an empty `events` list — so the history
would be silently dropped by exactly the operations that most need recording. Same class of bug as
`_reseed` rebuilding participants field-by-field (see WITHDRAWAL_DESIGN.md). Every regenerate path
must carry the log forward explicitly, and it must be pinned by a test, because nothing about the
code will remind anyone.

Open: whether `report_game` records per game or only at the clinch. Per game is truthful and
chatty — a best-of-7 becomes 7 events. Leaning truthful; the log is a history.

## Multi-stage

`Tournament` needs its own `events` for phase-level operations (`draft_phase`, `publish_phase`,
`advance_phase`, `edit_phase_result`), since those are not any single bracket's doing. Per-bracket
events stay on the phase's bracket.

A phase's brackets are *built*, not carried over, so a new phase starts with an empty log. That is
correct: it is a new bracket, and the previous phase's history belongs to the previous phase.

## Serialization and schema

Events serialize with the bracket. Pre-release, so **no `SCHEMA_VERSION` bump** — `events` is
additive and an old payload loads as an empty history, which is exactly right.

## Consequences to accept deliberately

- **Bracket equality now includes history.** `Bracket` is a plain dataclass, so `==` compares all
  fields. Two brackets with an identical board reached by different routes (one via a reported and
  then unwound result) stop being equal. No current test relies on the old behavior — the only
  whole-bracket equality assertions are round-trips, which still hold — but it is a real semantic
  change, not a free one.
- **Growth.** A 20-team double round-robin is 380 matches ≈ 380 events, each a small dict. That is
  nothing. No compaction or pruning in v1; a caller who does not want the history owns persistence
  and can drop it.
- **Always on, not opt-in.** A `config["audit"]` flag would make `reinstate` conditionally
  available, which is worse than the cost it saves.

## Open questions

- **Populating `Event.metadata`.** Three options: a `note=` parameter on every mutating op
  (invasive — a dozen signatures, and `report_result` already has a `metadata=` meaning *match*
  metadata, so two would be actively confusing); a post-hoc `annotate_event(bracket, seq, **meta)`
  returning a new bracket; or nothing at all, with the caller joining on `seq`. Leaning: the
  join-on-`seq` philosophy as primary, with `annotate_event` as the convenience. Not the `note=`
  parameter.
- **Does `unwind_result` record one event or one per cascaded match?** One, with the cascade in
  `data` — it is one decision.
- **Should `generate_*` record a "created" event (`seq=1`)?** Tidy, and gives the history an
  origin. Cheap. Probably yes.

## Proposed order

1. `Event` + `Bracket.events`, serialization, and recording on the report/unwind operations.
   Pin the regenerate-drops-the-log trap with a test first, since it is the one that will bite.
2. `Tournament.events` and the phase operations.
3. Withdrawal (`WITHDRAWAL_DESIGN.md` step 2) records its event, and `reinstate` lands with it.
4. `EXPUNGE` and its snapshot, last, as already planned.
