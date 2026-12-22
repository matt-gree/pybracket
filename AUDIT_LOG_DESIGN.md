# Audit log — design

**Status: implemented.** `Audit`, `Event`, `Bracket.events`, `Tournament.events`, serialization,
recording on every operation on the list below, `reinstate`, and `EXPUNGE`'s snapshot are all
**done**.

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

## Who and when: the caller's, always

An audit log promises who-changed-what-when. The library owns the **what**. The **who** and
**when** are real and belong in the log — but they come from the caller, on every call, with no
default.

### The clock

The library never calls `datetime.now()`. Not because a clock is unthinkable — an injectable one
with a test override would work fine — but because a library that stamps wall-clock time **cannot
record a season that already happened**. Import a 2019 season and every event is stamped with
today. Caller-supplied time handles live play and backfill through the same code path, and keeps
every operation a pure function of its inputs, which is the property the round-trip tests and the
immutable-ish story rest on.

So `at` is caller-supplied and optional, and typed `Any` rather than `datetime`: a unix int, an ISO
string, and a `datetime` are all fine, and it is not the library's business which. (A caller using
`bracket_to_json` must pick something JSON-serializable — the same contract `Participant.id`
already has.)

### Identity

The library carries an **opaque actor id** and interprets nothing. The precedent is exactly
`Participant.id`: "Caller-defined. int, UUID, str — library is agnostic."

What it must not grow is **TOs as entities** — no actor model, no roles, no permissions, no notion
of who is allowed to do what. That is authorization, it is an application concern, and a
storage-agnostic library has no business adjudicating it. A caller with a real TO record stores it
themselves and puts the id here, exactly as they already do for participants.

## The shape

```python
@dataclass(frozen=True)
class Audit:
    """Who did this, when, and why — all caller-supplied. Passed to any mutating operation."""
    by: Any = None                # opaque actor id; the library never interprets it
    at: Any = None                # caller-supplied timestamp; the library has no clock
    note: dict[str, Any] = field(default_factory=dict)   # anything else; never read

@dataclass(frozen=True)
class Event:
    seq: int                      # 1-based, monotonic within a bracket; the stable key
    op: str                       # "report_result", "withdraw", "with_fixtures", ...
    target: Any                   # the match id / participant id the op names, or None
    data: dict[str, Any]          # op-specific: what changed, plus undo data where needed
    audit: Audit                  # the caller's who/when/why; empty if they passed none

@dataclass
class Bracket:
    ...
    events: list[Event] = field(default_factory=list)
```

Every mutating operation takes one optional `audit: Audit | None = None`:

```python
b = pb.report_result(b, 12, winner_id, audit=pb.Audit(by="matt", at=ts))
b, signals = pb.withdraw(b, "bury", WithdrawalPolicy.EXPUNGE,
                         audit=pb.Audit(by="efl-board", note={"ref": "2019-08-27"}))
```

**One parameter, not three.** `by=`/`at=`/`note=` on a dozen signatures is a lot of churn, and a
bare `note=` would sit next to `report_result`'s existing `metadata=` — which means *match*
metadata — and be actively confusing. A single value object keeps each signature to one new
argument and can gain fields later without touching them again.

`op` is a string, not an enum. An enum would have to be exhaustive at every version, and an old
reader hitting a new member raises on load — for a field whose whole purpose is to be read by
things that did not write it, a string is the forgiving choice.

`seq` stays, but as an ordering key and a stable handle for `reinstate`, not as a join key for a
second store the caller has to maintain.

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

**One event per public operation call.** That is the whole rule, and it decides every case that
would otherwise need arguing:

- `unwind_result` cascades into a dozen downstream matches ⇒ **one** event, with the cascade in
  `data`. It was one decision by one person; the cascade is a consequence, not a series of acts.
- `report_game` is called once per game ⇒ **one event per game**, naturally. A best-of-7 is seven
  events because it was seven acts, possibly by seven different people.
- `generate_single_elim` and friends ⇒ **one** event, `seq=1`. The history gets an origin, and
  "who created this bracket, when" is exactly the kind of question a log exists to answer.

The operations: every `generate_*`, `report_result`, `report_game`, `report_draw`,
`report_choice`, `report_double_forfeit`, `play_tiebreak` / `cancel_tiebreak`, `set_tiebreakers`,
`add_participant`, `fill_seats` (a phase's bracket, when `fill_phase` seats somebody),
`edit_result`, `edit_game`, `end_series` / `resume_series`, `end_bracket` / `resume_bracket`,
`unwind_result`, `unwind_game`, `edit_swiss_result` / `unwind_swiss_*`, `withdraw` / `reinstate`,
`reseed`, `publish_bracket`, `set_best_of`, and the league transforms (`with_home_away`,
`with_points`, `with_best_of`, `with_cross_division`, `with_fixtures`).

Note this rule is about **history breadth**, and is deliberately separate from the snapshot rule
below, which is about **undo depth**. Per-game events are not a second copy of `Match.games`: the
games are the board, and the events are who put them there.

### The composition trap: a public op that calls another public op

The rule says one event per public *call*, so an operation built out of other public operations
must not record theirs. `edit_swiss_result` re-reports the corrected result via `report_result` and
re-pairs by looping `advance_swiss_round` — both recording ops — so left alone it would log a bare
`report_result` and an `advance_swiss_round` nobody called, while the `SwissEditPolicy` that threw
away two paired rounds went unrecorded. Exactly backwards: the policy is the part a TO would have
to explain.

The fix is a non-recording internal beside each recording public one — `report_result_unrecorded`,
`_advance_round_unrecorded`, alongside the older `unwind_result_unguarded` — with the public
wrapper doing nothing but delegating and recording. Any future op assembled from public ops needs
the same treatment.

This is the same distinction as the unwind cascade, one layer down: the re-pairing is a
*consequence* of one decision, not a series of acts. The multi-stage case is **not** an exception
to it — `edit_phase_result` does leave an `edit_result` on the bracket, but that
lands in a *different log* from the `edit_phase_result` event, and the rule is per log.

**The trap: most transforms regenerate rather than mutate.** `_rebuild_league` calls
`generate_league`, which returns a *fresh* `Bracket` with an empty `events` list — so the history
would be silently dropped by exactly the operations that most need recording. Same class of bug as
`_reseed` rebuilding participants field-by-field (see WITHDRAWAL_DESIGN.md). Every regenerate path
must carry the log forward explicitly, and it must be pinned by a test, because nothing about the
code will remind anyone.

## Multi-stage

`Tournament` has its own `events` for phase-level operations (`draft_phase`, `publish_phase`,
`revert_phase`, `preview_phase`, `fill_phase`, `enter_participant`, `break_tie`,
`set_phase_tiebreakers`, `edit_phase_result`, `unwind_phase_result`), since those are not
any single bracket's doing. Per-bracket events stay on the phase's bracket.

**Two logs, two granularities, and that is the point.** `edit_phase_result` records one
`edit_phase_result` on the tournament — the decision — and the phase's bracket records the
`edit_result` that carried it out. Neither duplicates the other: the
tournament log answers "what did the organizer do", the bracket log answers "what happened to this
board". "One event per public operation call" applies *per log*.

A phase's brackets are *built*, not carried over, so a new phase starts with an empty log. That is
correct: it is a new bracket, and the previous phase's history belongs to the previous phase.

### The phase build is the tournament's act

Every phase bracket's origin event is `phase_build`, naming the phase and group — never a
`generate_*`. Nobody called `generate_double_elim`; the tournament built the phase, and the log
should say the true thing.

This also settles what was an open question here. The two build paths recorded differently for no
reason anyone chose: elimination phases go through `build_single_elim`/`build_double_elim`, which
record nothing, while every other format goes through a `generate_*` wrapper, which records an
origin claiming a caller generated it. Removing the stamp reproduces it exactly — an elim phase
bracket's log reads `[]`, a round-robin's reads `['generate_round_robin']`. Both were wrong, in
opposite directions. `_stamp_origin` clears whatever the build path left and records one
`phase_build` for all of them.

### `advance_phase` records two events, not one

It is sugar for `draft_phase` + `publish_phase`, and both of those are public operations the caller
could have made separately. Collapsing them into a single `advance_phase` event would mean two
tournaments with identical boards compare unequal purely because of which convenience function
built them — so the two routes record the same history, and a test pins that.

### Known gap: `revert_phase` destroys history

Reverting a phase discards its brackets and their logs outright. The tournament log keeps the fact
of the teardown (and how many brackets went), but the play itself is gone and nothing can restore
it. That is acceptable because `revert_phase` is already the explicit teardown valve — the TO is
told exactly that, and re-drafting builds fresh. Worth revisiting only if an `unrevert` is ever
wanted, which would need the same kind of snapshot `EXPUNGE` does.

## Serialization and schema

Events serialize with the bracket. Pre-release, so **no `SCHEMA_VERSION` bump** — `events` is
additive and an old payload loads as an empty history, which is exactly right.

### Saving the board without its history

A database caller keeps each event as its own row, so the board it rewrites on every result
should not carry the whole history too: in a 20-team home-and-away season the history is 28% of
the payload by the last matchweek, and every save rewrites all of it.
`bracket_to_dict(b, include_events=False)` leaves it out.

That needs one thing the log alone could not give: **`Bracket.seq`**, the latest entry's number,
stored on the board. `record` numbers the next entry from it (`len(events) + 1` would restart at 1
on a board loaded without its history), `carry_history` carries it across a regenerate, and a
phase build resets it with the events. A payload from before `seq` takes it from its last event,
so the key is additive. It doubles as the row's optimistic-lock version.

So `events` may now be **partial**: all of the history, some of it, or none. The invariant is
that seqs rise and stay within `1..seq`. Only `reinstate` reads the history (the `withdraw`
entries, plus `reinstate` entries to see which are still open), so it alone needs entries loaded
back, via `bracket_from_dict(board, events=rows)`. When it finds no withdrawal and the history is
partial, it says to load those entries, rather than claiming there is no withdrawal.

## Consequences to accept deliberately

- **Bracket equality now includes history.** `Bracket` is a plain dataclass, so `==` compares all
  fields. Two brackets with an identical board reached by different routes (one via a reported and
  then unwound result) stop being equal. No current test relies on the old behavior — the only
  whole-bracket equality assertions are round-trips, which still hold — but it is a real semantic
  change, not a free one.
- **Growth.** A 20-team double round-robin is 380 matches ≈ 380 events, about 63 KB of a 224 KB
  payload by season's end. Small in memory, but a database caller rewrites the board on every
  result, so it saves the board without the history (above) and stores each event once.
- **Always on, not opt-in.** A `config["audit"]` flag would make `reinstate` conditionally
  available, which is worse than the cost it saves.

## Settled

- **Who/when are carried, not joined.** An earlier draft had the library record only the *what*,
  with the caller keeping `(bracket_id, seq, actor, timestamp)` in their own store and joining on
  `seq`. Rejected: it means two stores that must be kept in sync, and losing one loses half the
  record. It was routing around the clock and identity problems rather than answering them.
  `Audit` answers both.
- **One event per public operation call** — see above. `unwind_result` records one event with its
  cascade in `data`; `generate_*` records the origin at `seq=1`.

- **`reinstate` appends; it does not close the withdrawal event.** The log is append-only, and
  "withdrawn in matchweek 12, reinstated on appeal in matchweek 15" is the true history — a closed
  flag would erase the fact that it ever happened. Consequence to build against: `withdraw` events
  need an already-reversed check that reads *forward* for a matching `reinstate`, rather than
  reading a flag on the event itself.
- **`bracket_to_dict` includes events by default.** `include_events=False` leaves them out for a
  caller that stores them as rows; `Bracket.seq` keeps the numbering (above).
- **`Audit.at` is `str | int | float | None`, not `Any`.** A `datetime` would serialize only by
  being coerced to a string, so it would come back as a `str` and the bracket would stop
  round-tripping to itself. Narrowing the type moves the failure from `bracket_to_json` to the call
  site, where mypy catches it and no value is silently rewritten. (`by` stays `Any`, matching
  `Participant.id`, whose UUID case `_json_default` already handles.)

## Open questions

None outstanding. `reinstate` and `EXPUNGE` did raise their own, and both are answered in
WITHDRAWAL_DESIGN.md: the log is what `reinstate` reads to know which matches a withdrawal
touched, and it answers *before* the board is consulted, because an expunged participant is
supposed to be missing from it.

## Order

1. ~~`Audit` + `Event` + `Bracket.events`, serialization, `audit=` and recording on every
   bracket-level operation, and `generate_*`'s origin event.~~ **Done.** The
   regenerate-drops-the-log trap was pinned with a test first, and it caught all four transform
   paths.
2. ~~`Tournament.events` and the phase operations.~~ **Done.** Settled the `phase_build` origin
   and `advance_phase`'s two events; found the Swiss gap below.
3. ~~The Swiss edit family records, closing that gap.~~ **Done**, and it surfaced the composition
   trap above — the log now carries the `SwissEditPolicy`, which was the point.
4. ~~Withdrawal (`WITHDRAWAL_DESIGN.md` step 3) records its event, and `reinstate` lands with it.~~
   **Done.** `reinstate` reads its withdrawal back off the log — the first thing to *consume* the
   history rather than only append to it, which is what the log was pulled ahead for.
5. ~~`EXPUNGE` and its snapshot, last, as already planned.~~ **Done.** The snapshot rule held: it
   stores the participant and matches EXPUNGE removes, and nothing else, because that is exactly
   what the board no longer has. It is stored *serialized* rather than deep-copied — an event that
   only round-trips in memory is undo that stops working the moment the caller saves, and the
   caller owns persistence. See WITHDRAWAL_DESIGN.md for the stat-key trap that came with it.
