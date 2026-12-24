# Participant withdrawal — design

**Status: implemented, and complete.** `Participant.withdrawn`, `FORFEIT_REMAINING`,
`VOID_REMAINING`, `EXPUNGE` and its snapshot, `withdrawal_impact`, `reinstate` (including into a
paired-past Swiss event, via `swiss_policy=`), and tournament-level `withdraw_participant` +
skip-and-promote. Nothing on this page is outstanding.

A participant who stops competing part-way through: a team folding mid-season, a player dropping
out of a Swiss event after round 3, an entrant disqualified between phases. The library currently
has no concept of this at all.

## The problem

`Participant` is fixed at generation. There is no withdrawal, late-add, or substitution anywhere
in the library; `FORFEIT` and `WALKOVER` exist only as per-match `AdvancementType` values, which
say "this one match was conceded", not "this competitor is gone".

Today the caller's only move is to report a forfeit on each remaining match by hand. That works
for elimination, and breaks for everything else:

**Swiss — a real bug, not a missing convenience.** `advance_swiss_round` pairs from

```python
ids = [p.id for p in b.participants]              # formats/swiss.py:180
pairings, bye_id = pair_fn(b.participants, ...)   # formats/swiss.py:195
```

unconditionally. **Fixed in step 3** — `_advance_round_unrecorded` now pairs the field that has
not withdrawn — but the shape of the bug is worth keeping, because it is what the flag exists
for. A withdrawn player was paired into *every* remaining round. The caller forfeits
each one as it appears, and each forfeit is a real result — `_REAL` in `tiebreakers/base.py:12`
counts `FORFEIT` — so the withdrawn player keeps accruing a record, and whoever draws them gets a
free win. Worse, those phantom results distort **Buchholz** for everyone the player ever faced:
the tiebreaker sums opponents' scores, and this opponent's score is now noise. There is no way to
express "stop pairing this person", because nothing reads such a thing.

**League — the season never ends.** Fixtures are all pre-generated at `generate_league`, so a
dropped team's remaining fixtures sit `READY` forever and `is_complete()` never returns `True`.

**Elimination survives it.** A withdrawn entrant occupies exactly one live match; report a forfeit
and the bracket carries on correctly. Single elim, double elim, and gauntlet need nothing here.

**Multi-stage leaks.** `_source_finishers` resolved qualifiers by id out of `t.participants`, so a
team that withdrew during the season still qualified for the playoffs and got built into the next
phase's bracket. **Fixed in step 4** — it now filters the withdrawn out, which *is*
skip-and-promote, because `_resolve` selects by index into that list.

## Why the library will not just pick

The standings question has no single right answer. A team that played 12 of 18 games sits in the
table next to teams that played 18. Three real competitions answer this three different ways:

- **Forfeit the rest** — the withdrawn side concedes every remaining fixture. Common in esports
  and in most Swiss events. Preserves "everyone played N games".
- **Void the rest** — the fixtures simply do not happen. The table shows a team on 12 played and
  everyone else on 18, and the reader is trusted to understand.
- **Expunge the record** — the team is struck from the competition as if it never entered, and
  results *already played against it* are erased. This is the EFL's rule, applied to Bury FC in
  2019.

Which is correct depends on the competition's own rulebook, not on anything the library can see.
So, exactly as with `SwissEditPolicy` (see `SWISS_EDIT_DESIGN.md`) and with stat names and
tiebreaker order: the caller owns the policy, the library owns the mechanics. What the library
owes is to never do it silently, and to make each choice's consequences visible.

## A forfeit is a win and a loss, and nothing else

Worth stating because an earlier draft of this document got it wrong, and the mistake is an easy
one to make twice — it *was* made twice. That draft said a forfeit gives the opponent "3–0"; the
implementation then put `{"goals": (0, 3)}` back in as the illustrative example, in the README and
in `withdraw`'s own docstring. Both are the same error wearing different clothes.

**A 0–3 forfeit award is a holdover from traditional points-based scoring systems, and it is not
this library's to know.** It is one league's convention, not a fact about forfeits, and hardcoding
it anywhere — including in an example — is the library naming a stat and endorsing a rulebook.
The library names no stat. A forfeit is an `AdvancementType.FORFEIT` win for the opponent and a
loss for the withdrawn side. That is the entire fact the library holds.

The lesson for anyone extending this: an example is not a neutral place to put a convention. It
is read as the default, which is precisely how the mistake came back.

If a competition awards a nominal scoreline, that is caller-supplied: `report_result` already
takes an optional `stats=` (`engine.py:354`), defaulting to `None`. So `withdraw` takes an
optional pass-through, and the numbers in it are always the caller's:

```python
withdraw(b, team, WithdrawalPolicy.FORFEIT_REMAINING)                   # just W/L
withdraw(b, team, WithdrawalPolicy.FORFEIT_REMAINING, stats={"runs": (0, 9)})
```

Default is no stats. Wins and losses are the whole of it unless the caller says otherwise.

**The ordering is not `report_result`'s.** That sugar is positional — `(participant1,
participant2)` — and it cannot mean anything across a *set* of matches: a withdrawing team is
participant1 in some fixtures and participant2 in others, so one fixed ordering would credit the
withdrawn side with the opponent's numbers in half of them. So `withdraw`'s pairs are ordered
`(withdrawn, opponent)` and re-ordered into each match's own slots. The explicit per-id dict form
is refused for the same reason: there is no single opponent id to key it by.

## Where the state lives

This is the load-bearing decision, and the invariants force most of it.

Withdrawal is **forward-looking state**: "do not pair this player in round 5" is a fact about a
round that does not exist yet, so no `Match` can carry it. It must be persisted somewhere the
engine reads. Per `CLAUDE.md` the engine never reads `Match`/`Game` metadata — metadata is caller
scratch. `Participant` has no `metadata` field at all; it has `stats`, which is caller-owned by
the game-agnostic invariant. Putting withdrawal in `stats` would mean the library naming a stat,
and is out.

So a withdrawal marker has to be a **new blessed channel**, in the same sense that a draw is a
real result (`AdvancementType.DRAW`) rather than metadata.

**Decision: a typed field on `Participant`.**

```python
@dataclass
class Participant:
    id: Any
    seed: int
    name: str
    stats: dict[str, Any] = field(default_factory=dict)
    withdrawn: bool = False   # new
```

A bool, not `withdrawn_after_round: int`: for `FORFEIT_REMAINING` and `VOID_REMAINING` the round
is recoverable from the board, and for `EXPUNGE` it lives in the retained results (below). The
field defaults, so every existing call site keeps working.

The alternative is `bracket.config["withdrawn"] = {id, ...}`. `config` is already an engine-read
channel (`rounds`, `pairing_method`, `points_system`, `manual_schedule`), so it would not break
the invariant. It is rejected because it is untyped, invisible to mypy, and puts participant state
somewhere `Participant` isn't — a caller reading a standings row has no way to see it.

### Two traps this creates

1. **Every field-by-field rebuild drops unknown fields.** There are **three**, not the one this
   doc originally named: `_reseed` in `tournament/phases.py` (crossing a phase boundary), `_reseed_rebuild`
   in `operations.py` (`reseed()` regenerates rather than mutates), and `_participant_from_dict`.
   A new field is silently lost at each. All three carry it explicitly and all three are pinned by
   a test — the phase-boundary one is not reachable until step 4, and is pinned anyway, because
   this is the kind of thing that passes review and fails in a season.
2. **`_participant_from_dict` defaults it.** `utils/serialization.py:61` uses `d.get(...)`, so old
   payloads load fine.

### The marker is not the mechanism

The flag only stops *future* pairings. Everything else is materialized into the matches at
withdrawal time, so standings keep re-deriving from the board — the property `StandingsContext`
already relies on ("Everything is re-derived from the matches, so edits self-correct"). No
standings code learns a new input; it just sees different matches.

## The surface

```python
class WithdrawalPolicy(Enum):
    FORFEIT_REMAINING  # unplayed matches become FORFEIT wins for the opponent
    VOID_REMAINING     # unplayed matches become NOT_NEEDED; nobody is credited
    EXPUNGE            # erase the record entirely, including results already played

withdrawal_impact(bracket, participant_id, policy) -> WithdrawalImpact
withdraw(bracket, participant_id, policy, *, stats=None) -> (Bracket, [UnwindSignal])
reinstate(bracket, participant_id, *, swiss_policy=None) -> (Bracket, [UnwindSignal])

withdraw_participant(tournament, participant_id, policy, ...) -> (Tournament, [UnwindSignal])
```

`withdraw` returns a new `Bracket` and signals, matching `unwind_result`. Voided and expunged
results come back as `UnwindSignal`s carrying the match's own metadata, so the caller can scrub
game records — the existing convention.

### The policies

**FORFEIT_REMAINING** — every unplayed match involving them becomes `AdvancementType.FORFEIT` for
the opponent. Played results stand. `is_complete()` starts working again because the matches are
`COMPLETED`. The withdrawn team finishes with a full record. This is the sane default and the one
most callers want.

**VOID_REMAINING** — every unplayed match involving them becomes `NOT_NEEDED`. Nobody is credited.
`is_complete()` works: verified at `engine.py:827`, which blocks only on `READY`/`PENDING`/
`PENDING_CHOICE`, so `NOT_NEEDED` already means "existed in the structure, never needed to be
played". The table now has uneven games-played, which is the caller's to render — and is precisely
why they'd choose this policy. An elimination raises: a voided match sends nobody on, so everyone
after it would wait for an opponent who never comes.

**A withdrawn player's later matches.** In an elimination they may already have won their way into a
match whose other side isn't known, or be due to drop into the losers bracket. Such a match is
forfeited when the opponent arrives, and marked `metadata["conceded"]` so that `reinstate` can find
it. This happens on arrival only: an organizer can still correct an earlier result of theirs.

**EXPUNGE** — erases results *already played*, which retroactively changes **other** participants'
records. A team that beat the withdrawn side loses that win.

**It removes rather than marks, and this was the step's one real design decision.** The draft of
this section said "unwind each played match against them, then void the rest", leaving the
participant on the board with a settled, empty record. That cannot be built, because two things
this document says are incompatible: "Settled" requires that an expunged participant *not appear
in the standings*, and `get_standings` builds a row for every id in `bracket.participants`. Marking
their matches leaves them in the table on nothing, and the only way to drop that row is to teach
the ranking engine to special-case a withdrawal — a new input to the one piece of the library this
whole feature was shaped to keep ignorant. So: the participant and every match of theirs leave the
bracket outright. Standings exclusion then costs nothing, because there is nothing to exclude.

That is also what "struck from the competition as if it never entered" actually means, and the
draft's own next clause — "what remains is a smaller, valid round-robin" — was already describing
removal. A round-robin with a ghost team holding all-`NOT_NEEDED` fixtures is not smaller; it is
the same size with holes in it.

The costs, accepted: match ids vanish, so the caller's stored rows for them are orphaned (every
removed match comes back as an `UnwindSignal` carrying its metadata, which is the existing channel
for telling them to scrub); and `withdrawn` is never set by this policy, because a participant who
is not on the board cannot be paired into anything, which is the only thing the flag does.

**No unwind pass, either — also a departure.** The draft asked for one, so that erasing a played
result could not corrupt whatever was resolved from it. But that danger is precisely what confines
this policy to league and round-robin, where no match has a next-match pointer and nothing was ever
resolved from these results. Unwinding a match that is about to be deleted clears downstream state
that does not exist. It looks like safety and is ceremony, so it is not there.

**Scope: league and round-robin only. Swiss and elimination raise.**

- **League / round robin** — coherent, and where the real-world precedent is. Nothing advances
  from these matches — no next-match pointers at all — so removing one cannot strand a slot
  somebody else was filled into. What remains is a smaller, valid round-robin.
- **Elimination** — incoherent. You cannot un-play a bracket somebody advanced through: the slots
  the expunged entrant vacated were filled by real people who then played real matches. Raise, and
  name `FORFEIT_REMAINING` in the error rather than doing something creative.
- **Swiss** — raise, for now. Expunging removes whole *rounds* from the players who faced them, so
  the field ends on genuinely different round counts, and the score groups every later pairing was
  derived from stop reconciling with the standings.

  This is worth separating from byes, because they look similar and aren't. A bye is uneven
  *opponents* but not uneven *rounds* — the player still holds a round-N slot and normally scores
  for it. Expunge removes the round outright.

  If Swiss `EXPUNGE` is ever wanted it must take a `swiss_policy=` and raise without one, exactly
  as `edit_phase_result` does: expunging a played result moves the standings later rounds were
  paired from, and no pointer links back. That is the `SwissEditPolicy` problem again, not a new
  one. But making it *mean* anything also needs virtual-opponent handling for Buchholz, which is a
  substantial piece of chess-specific machinery. Not without a concrete reason to.

### `withdrawal_impact`

A pure preview, mirroring `swiss_edit_impact`, so the choice is informed before it is made:

| field | meaning |
| --- | --- |
| `unplayed` | match ids they have left to play (what `FORFEIT_REMAINING` forfeits and `VOID_REMAINING` voids; `EXPUNGE` removes these *and* `played`) |
| `played` | match ids already played against them (non-empty ⇒ `EXPUNGE` rewrites others' records) |
| `opponents_affected` | ids whose record the policy changes, and by how much: the free wins `FORFEIT_REMAINING` hands out, or the played results `EXPUNGE` takes back. Empty for `VOID_REMAINING`, which credits nobody |
| `series_voided` | match ids whose game log the policy discards — part-played ones for the settling policies, *every* one of theirs under `EXPUNGE`, finished series included |
| `standings_delta` | before/after positions, for a confirmation screen. Under `EXPUNGE` this reports where everyone *else* lands: the expunged participant has no rank afterwards, and "removed" has no honest integer |

`is_noop` is policy-aware: nothing left to play makes the two settling policies equivalent, but
`EXPUNGE` still takes them out of the field, so it is never a no-op.

`swiss_edit_impact` has a caught-in-review bug worth not repeating: an early version probed
policies against a **shared** bracket, so one probe's mutation poisoned the next. Probe against
throwaway copies.

As built, the preview and the act *are the same code*: both call `_apply`, which works on its own
copy, and `withdraw` is `_apply` plus the history entry. So they cannot drift, and the shared-
bracket bug has nowhere to live.

## Reinstate — reads the log, not the board

**Built.** TO decisions should be reversible, so `reinstate` landed with step 3 — once the audit
log existed to carry what the board could not.

To undo a withdrawal you must know *which matches the withdrawal touched*. Nothing distinguishes
them:

- **`FORFEIT_REMAINING`** writes `AdvancementType.FORFEIT`, which is exactly what a team that
  no-showed one game mid-season also writes. Inferring "unwind their forfeits" would silently
  discard a real forfeit the TO meant to keep.
- A marker on the match is not available: the engine never reads `Match` metadata, which is the
  whole point of that invariant.
- **`VOID_REMAINING`** is the easy one — `NOT_NEEDED` does not otherwise occur in standings
  formats, so those matches *are* identifiable. But a policy-dependent reinstate that works for one
  policy and not the other is worse than none.

`Participant.withdrawn_after_round: int` was considered and rejected as a fix. It closes the Swiss
case exactly, since Swiss rounds are strictly sequential and everything after round N involving
them is withdrawal-created. It does **not** close the league case, which is the headline one: a
league's fixtures all pre-exist and can be played out of order, so a *postponed* matchweek-2 game
may still be unplayed when a team withdraws after matchweek 3. `withdraw` forfeits it; a
"round > 3" rule never finds it again.

So reinstate reads its withdrawal off the audit log, which is the natural home for "what did this operation
change" and closes both cases exactly. This is what makes the log load-bearing rather than
speculative: it is the thing standing between the TO and reversibility — and it is why the log was
pulled forward ahead of this work. See [AUDIT_LOG_DESIGN.md](AUDIT_LOG_DESIGN.md).

It refuses rather than guesses in three cases: the participant has no withdrawal on record (a
hand-set flag is not a record); a match the withdrawal touched has been reported or edited since
(reinstating would clobber the organizer's later correction); or the match is gone entirely,
because `with_fixtures` rebuilt the tail under it.

**Swiss, once a later round is paired — built, and the prediction held.** Reinstating hands an
opponent's forfeit win back, which moves the standings those rounds were paired from — and no
pointer links back to them. That is the `SwissEditPolicy` problem again, not a new one, so
`reinstate` takes a `swiss_policy=` with the same shape as `edit_swiss_result`'s and raises
without one. `SWAP` is indeed the odd one out and is refused: it trades two entrants' later
pairings because a result changed hands, but a reinstatement *un-plays* the match rather than
re-deciding it, so there is no swap to make — and the player coming back has no later pairings to
trade, having been left out of them. Reinstating *before* the next pairing needs no policy at all,
and remains the common case.

Two things that had to be got right, neither of which an edit faces:

- **The match returns unplayed, so nothing can be paired from it yet.** `_repair_up_to` already
  stops at an incomplete frontier — its docstring anticipated this exact caller — so `REGENERATE`
  drops the later rounds and hands the next `advance_swiss_round` back to the organizer, rather
  than pairing a round out of an unfinished one.
- **The flag must be cleared before any re-pairing runs.** The pairing filter skips the withdrawn,
  so a player still flagged when `REGENERATE_UNPLAYED` re-pairs would be left out of the very
  round being regenerated to include them — the original bug, reintroduced by its own undo.

`REGENERATE` can destroy rounds that were genuinely played, so `reinstate` returns
`(Bracket, [UnwindSignal])` like `withdraw`: the convention is that discarded results always come
back. That is a signature change, taken pre-release where it is cheap.

Note this also settles `withdrawn` as a **bool**: the log carries the "when", so a round number on
the participant would be a second copy of it.

## Substitution — the schedule moves, the identities do not

**Implemented** (2026-07-17). `substitute(bracket, out_id, replacement, *, audit=None)` covers the
third lifecycle event: someone drops *and somebody else steps in*. `withdraw` settles a leaver's
remaining matches; `substitute` re-points them instead — every unresolved slot (`READY`/`PENDING`)
naming the leaver is handed to the newcomer, the leaver is marked `withdrawn` (which is what stops
their future Swiss pairings), and one `substitute` event records the handoff. Like everything else
in this document, it writes only to the board: the ranking engine learns nothing, so both
identities appear in standings and placements — the leaver frozen at the handoff, the newcomer
accumulating from zero — which is exactly the "both on the leaderboard" a TO expects.

The other convention — the stand-in **inherits the record** — is continuity, and it is served by
*not* substituting: a participant id names an entry, not a person, so the new player takes over
the entry's remaining matches and its run at the standings stays live (a fresh 0–0 late in a
season could never contend, which is why leagues that care about the race use this convention).
The record never *transfers* — that would mean falsifying played results or teaching the ranker
about identity — the entry's record simply continues. `rename_participant` (operations.py) is the
audited bookkeeping of that handoff: display name follows the new player, one event in the
history, who/why in the `Audit.note`. Both conventions are implemented; neither is the default.

Consequences that fall out rather than being coded:

- **All formats, no Swiss policy.** No result moves, and only the frontier round can hold an
  unplayed pairing, so no paired-past round is disturbed; later rounds pair the newcomer from
  standings like a FIDE late entrant. In elimination, placements already rank by *last contested
  completed match*, so the leaver places at the stage where they stopped.
- **The newcomer joins the leaver's division roster** (the roster is board state every division
  read-model resolves through), and the leaver *stays* on it — their played record still belongs
  in that division's table. League schedule metadata (`home_id`/`away_id`) the library itself
  wrote is re-pointed; caller metadata is not touched.
- **A mid-series match is voided game by game** with a `series_voided` signal per series, the
  same convention as `withdraw` — the newcomer starts the series fresh.
- **A substitution is not a withdrawal**: no matches were settled by policy, so `reinstate`
  correctly refuses (no withdrawal on record). Bringing a substituted-out player back is another
  substitution — pass their existing (withdrawn) `Participant` as `replacement` and they are
  reactivated in place rather than duplicated. A brand-new replacement needs a fresh id and an
  unused seed (the leaver keeps theirs); in a `DRAFT` bracket the op refuses and points at
  `with_participants`, because before play there is nothing to hand over.

## Late entry — the door swings both ways (**done**)

The same lazy pairing that makes withdrawal cheap in Swiss makes *arrival* cheap:
`add_participant(bracket, participant, audit=)` (operations.py) appends a newcomer to a
started Swiss event, and the next `advance_swiss_round` pairs them, because "the field" is
re-read from `bracket.participants` every time a round is paired. The rounds they missed
score zero — the FIDE default for late entries — which needs no engine change at all: a
smaller record is simply a smaller record, and the entrant lands in the bottom score group.

Every other format's schedule is generated up front, so there the newcomer has to be fitted in.
A round robin or league gives them fixtures (`formats/late_entry.py`). If they are given a slot that
belonged to somebody who withdrew, and that player is reinstated, the restored match moves to another
round. An elimination gives them the empty side of a first-round bye that nobody has played on from.
A double elimination leaves its byes out of the board, so `unfold_byes` (`formats/double_elim.py`)
puts them back first and `fold_byes` removes the ones still unused. A gauntlet has no room, and its
field is reshaped with `with_participants` while nothing has been played
(also the right tool for a Swiss round 1 with no results yet, since it re-pairs round 1
rather than benching the newcomer). Refused once the final round is paired: there is
nothing left to enter. One event (`add_participant`, target = the id,
`joined_after_round` in data). A withdrawn id is refused with a pointer — coming *back*
is `reinstate`, and handing the schedule on is `substitute`; entering is neither.

Credit for missed rounds — first left unbuilt, then built once the general mechanism
existed: **awarded byes**. `Match.bye_credit` (`ByeCredit.WIN`/`DRAW`/`ZERO`) puts the
credit on a real bye match, so the board stays the source of truth and the standings
engine learns nothing new — a `DRAW` credit is one more draw in the record, mapping to
any points scale (chess ½, football 1). `add_participant(bye_credit=)` awards one per
missed round; `advance_swiss_round(byes={pid: credit})` is the same mechanism for a
*requested* bye (the chess "I can't make round 3" flow), sitting the player out of the
pairing for that round. A structural bye carries no credit and scores the format default.
Awarded byes count as byes for the pairing-allocated-bye exclusion (FIDE C.04.2); only a
repeated full-point award is guarded (`allow_repeats=`) — a player may legitimately
request two half-point absences.

## The audit log — now a prerequisite

See [AUDIT_LOG_DESIGN.md](AUDIT_LOG_DESIGN.md). It was briefly listed as a non-goal in `CLAUDE.md`;
that bullet was wrong and has been removed.

It started out as a nice-to-have that this design deliberately did not couple to, and it ended up
sequenced *first*, because two things this design wants turn out to be impossible without it:

- **`reinstate`** cannot identify the matches a withdrawal forfeited (above).
- **`EXPUNGE`** destroys results that reinstating must put back.

Nothing else here depends on it. `Participant.withdrawn`, `FORFEIT_REMAINING` and
`VOID_REMAINING` need no log — they are a flag plus materialized matches, building no competing
history mechanism the log would have to absorb. Every other step needs nothing from it.

## Multi-stage — **done**

`withdraw_participant(tournament, ...)` applies the policy to the phase in flight, marks the entry
in `t.participants`, and stops the qualification leak at `_source_finishers`.

It uses the *public* bracket-level `withdraw` to do the work, deliberately: the phase's bracket
records `withdraw` in its own log while the tournament records `withdraw_participant` in its own.
Different logs, so this is not the composition trap — and it is what lets `reinstate` find the
withdrawal on the bracket it actually happened to.

**Backfill: skip-and-promote, into a draft the TO can edit.** A team withdrawing from 2nd place in
the league had a playoff slot; the next finisher takes it. But the TO gets the final say, and the
mechanism for that already exists — `draft_phase(t, phase, new_seed_order=[...])` is exactly the
"organizer reviews before it counts" hook. So promotion produces a **draft**, not a fait accompli,
and a TO who wants something other than straight promotion reorders or replaces it there. No new
surface needed.

For a phase already **live**, raise — and note this is *live*, not *published*, which is what this
section originally said. A built `DRAFT` is a seeding decision the TO has already made, and
silently rebuilding it would discard a manual `new_seed_order` just as surely as rebuilding a
published bracket would disrupt play. So the rule is the one `edit_phase_result` already uses, and
`withdraw_participant` reuses its gate wholesale: raise, name the phases to `revert_phase`, and
let the caller re-draft deliberately. `withdrawal_changes_advancement` previews it.

**The gate needs no before/after re-resolve, and the argument is worth keeping** — the obvious
worry is that `FORFEIT_REMAINING` hands every remaining opponent a free win, so it could reorder
the table a downstream phase drew from and invalidate a bracket that never held the departing
team. It cannot. `draft_phase` refuses until every source phase is *complete*, and a complete
phase has no unplayed matches — so by the time a dependent is live, a withdrawal has nothing left
to forfeit there and can only change who is a *member*. Being in a live phase is therefore the
only way to invalidate one. (`edit_changes_advancement` does re-resolve, because an edit really
can move a complete source's ranks. Copying its shape here would have been dead code pretending
to protect something.) A preview is live but holds placeholders, so it is never invalidated — it
is provisional by construction.

Note there is no record carry-over between phases (a stated non-goal), so a withdrawal in phase 1
has no arithmetic effect on phase 0's table. It only changes who is *in* phase 1.

## The unplayed-tail rebuild — **done**

The thing a TO most wants after a team drops — reshuffle the rest of the season — was exactly the
thing the transforms refused. `_rebuild_league` raises once any result exists, so `with_home_away`
and friends are start-of-season-only, by design.

`with_fixtures(league, fixtures, from_matchweek=13)` is the missing primitive, and **has landed**
(step 1 below). Played matchweeks are frozen; matchweek 13 onward is replaced by the supplied
fixtures. Same idea as `SwissEditPolicy.REGENERATE_UNPLAYED`, and it composes with the `fixtures=`
escape hatch: the TO solves whatever constraints they have and hands in the tail. It is
deliberately *not* a regenerate-the-schedule call — the library does no constraint solving (a
non-goal), and after a withdrawal the remaining schedule is unbalanced in ways only the TO can
adjudicate. See LEAGUES_DESIGN.md §6.

It was separable from withdrawal, and shipped on its own.

## Schema version

**No bump.** The project is pre-release, and `withdrawn` is an additive key that old payloads load
correctly by default.

For the record, the argument that *would* force a bump post-release: a v1 reader loading a v2
payload accepts it (the stamp says 1) and silently drops the flag, and a dropped withdrawal is not
cosmetic — the Swiss bracket re-pairs the departed player. Pre-release, this is not worth a flag
day for the majority of payloads that contain no withdrawal. Revisit at 1.0.

## Settled

- **Standings display — built.** A withdrawn participant appears under `FORFEIT_REMAINING` (they
  have a record) and does not under `EXPUNGE` (they don't). Under `VOID_REMAINING` it is a display
  choice, so `Standing.withdrawn` mirrors the flag and the caller decides. The library renders
  nothing. This requirement is what decided EXPUNGE's shape: see the policy above.
- **Multiple withdrawals compose — built, and it did fall out.** Expunging team A and forfeiting
  team B in the same league, *including the match they played each other*, gives the same answer in
  either order, and so does reinstating two expunged teams in either order. The rule: expunged
  means the games go, so A's match against B is gone from B's record too. It falls out because
  removal is a set operation and each expunge carries its own snapshot — nothing consults the
  order. Pinned by a test rather than left to luck.
- **Placements.** An entrant who forfeits out places where they were eliminated, and the forfeit is
  recorded on the match (`AdvancementType.FORFEIT`) so the caller can label it.
- **Swiss `reinstate` after a later round is paired — built, via `swiss_policy=`.** This was the
  last thing outstanding, and it turned out to reuse `edit_swiss_result`'s vocabulary wholesale
  rather than needing the "substantial chess-specific machinery" feared below. Two things differ
  from an edit, and both were already handled: the match comes back *unplayed* rather than
  re-decided, so `_repair_up_to` stops at the incomplete frontier and leaves the next
  `advance_swiss_round` to the organizer (its docstring already anticipated exactly this); and the
  reinstated player must be un-flagged *before* any re-pairing runs, or the pairing filter leaves
  them out of the very rounds being regenerated to include them — the original bug, reintroduced
  by its own undo. `SWAP` is refused: it trades two entrants' later paths when a result changes
  hands, and there is no new winner to trade for. `REGENERATE` can destroy played rounds, which is
  why `reinstate` now returns `(Bracket, [UnwindSignal])` like `withdraw` does — the convention is
  that discarded results always come back.
- **Byes and parity — no teeth after all.** A withdrawal does flip the parity of an odd-sized
  Swiss field, so the bye moves from the round of withdrawal onward. But the pairing functions
  take the field as an argument and `_bye_recipients` reads it off match history, which the
  withdrawal does not rewrite: a smaller field is simply a field, and "already had a bye" still
  reads true for whoever had one. Pinned by a test.
- **The snapshot and the caller's storage.** `EXPUNGE`'s snapshot is serialized (`_match_to_dict`),
  not deep-copied, because a season *will* be saved between the withdrawal and the change of mind —
  undo that only survives in memory is undo that breaks the moment somebody saves. One trap came
  with that, and it is pinned: JSON keys objects by string, and `_coerce_bracket_stat_ids` walks
  `bracket.matches` on load but never the snapshots parked in `bracket.events`. Without an explicit
  coercion on restore, reinstating a saved league puts back `{"runs": {"1": 9.0}}` against
  participant `1`, and every stat tiebreaker silently reads zero. Anything else that ever parks
  board state in an event inherits this.
- **The division roster is part of the board.** A divisioned league also names the participant in
  `config["divisions"]`, which every division read-model (`division_standings`,
  `phase_results(group=)`, qualification) resolves ids through — so `EXPUNGE` strikes them from
  their roster too, and the snapshot records the division *index* (not a slot: two overlapping
  expunges shift each other's positions, and snake-dealt rosters are seed-ordered, so reinstate
  restores membership and re-sorts by seed). A snapshot without the key predates this cleanup and
  restores membership-only, which is right for those payloads: their expunge never left the roster.

## Proposed order

1. ~~`with_fixtures(..., from_matchweek=)`~~ — **done.** Independent, useful alone, unblocks the
   reshuffle case.
2. The **audit log** ([AUDIT_LOG_DESIGN.md](AUDIT_LOG_DESIGN.md)) — pulled ahead of the rest of
   this work, so withdrawal lands reversible in one piece rather than arriving twice. Pre-release,
   so there are no users to keep waiting on the Swiss bug fix, and no one-way doors is worth more
   than shipping it a bit sooner.
3. ~~`Participant.withdrawn` + `FORFEIT_REMAINING` + `VOID_REMAINING` + `withdrawal_impact`, plus
   `reinstate` on the log.~~ **Done.** Fixed the Swiss re-pairing bug. Settled the stats ordering
   (not `report_result`'s) and found a third field-by-field rebuild site the traps section had
   missed; left Swiss reinstate-after-pairing raising.
4. ~~Tournament-level `withdraw_participant`, skip-and-promote into a draft.~~ **Done.**
   Reused `edit_phase_result`'s gate rather than inventing one, and narrowed "raise for a
   published phase" to "raise for a *live* one". Established that the gate needs no before/after
   re-resolve (above).
5. ~~`EXPUNGE`, league and round-robin only, with its snapshot.~~ **Done.** Removes rather than
   voids — the standings requirement above left no other shape — and skips the unwind pass the
   draft asked for, which had nothing to protect in the two formats this policy is confined to.
