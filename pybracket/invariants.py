"""Structural checks that every valid bracket passes, whatever happened to it.

``check_invariants`` is the safety net a caller runs before it stores a bracket: if an operation
ever returns a corrupt board (a winner who never reached the next match, a READY match with an
empty slot, a schedule that has someone playing twice in one round), the check refuses it and
the stored version stays as it was. The copy every operation makes protects the *input*; it
cannot catch an operation that returns normally with a wrong result. This can.

It reads the board only, never the history, and costs a few percent of one operation (one pass
over the matches plus the feeder graph), so it is cheap enough to run on every write.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .advancement.engine import draws_allowed
from .advancement.queries import is_complete
from .errors import InvariantError
from .formats.league import round_limit
from .models.bracket import Bracket
from .models.enums import (
    PLAYED_RESULTS,
    STANDINGS_FORMATS,
    AdvancementType,
    BracketSide,
    BracketState,
    MatchStatus,
)
from .models.match import Match
from .models.series import series_over

__all__ = ["bracket_violations", "check_invariants"]

_SETTLED = (MatchStatus.COMPLETED, MatchStatus.BYE)


def check_invariants(bracket: Bracket) -> None:
    """Raise :class:`~pybracket.InvariantError` listing every violation, or return ``None``."""
    problems = bracket_violations(bracket)
    if problems:
        raise InvariantError(problems)


def bracket_violations(bracket: Bracket) -> list[str]:
    """Every structural rule the bracket breaks, as readable sentences. Empty when it is valid."""
    out: list[str] = []
    _check_ids(bracket, out)
    if out:
        return out  # the rest index by id; duplicate ids would only produce noise
    by_id = {m.id: m for m in bracket.matches}
    known = {p.id for p in bracket.participants}
    waiting = set(bracket.config.get("awaiting", ()))
    if waiting - known:
        out.append(f"{sorted(waiting - known)} are awaited but not in the bracket.")
    for m in bracket.matches:
        both = {m.participant1_id, m.participant2_id}
        if waiting & both and m.status in (MatchStatus.READY, MatchStatus.COMPLETED):
            out.append(f"Match {m.id}: {m.status.value} with a player who hasn't qualified yet.")
    withdrawn = {p.id for p in bracket.participants if p.withdrawn}
    _check_rounds(bracket, by_id, out)
    for m in bracket.matches:
        _check_match(bracket, m, by_id, known, withdrawn, out)
    _check_feeders(bracket, by_id, out)
    _check_one_match_per_round(bracket, out)
    _check_state(bracket, out)
    _check_history(bracket, out)
    _check_divisions(bracket, out)
    return out


def _check_ids(bracket: Bracket, out: list[str]) -> None:
    for kind, ids in (
        ("participant", [p.id for p in bracket.participants]),
        ("match", [m.id for m in bracket.matches]),
    ):
        dupes = sorted((i for i, n in Counter(ids).items() if n > 1), key=repr)
        if dupes:
            out.append(f"Duplicate {kind} ids: {dupes}.")


def _check_rounds(bracket: Bracket, by_id: dict[int, Match], out: list[str]) -> None:
    placed: Counter[int] = Counter()
    for r in bracket.rounds:
        for mid in r.match_ids:
            placed[mid] += 1
            if mid not in by_id:
                out.append(f"Round {r.number} ({r.bracket_side.value}) lists missing match {mid}.")
    for mid, n in placed.items():
        if n > 1:
            out.append(f"Match {mid} is listed in {n} rounds.")


def _check_match(
    bracket: Bracket,
    m: Match,
    by_id: dict[int, Match],
    known: set[Any],
    withdrawn: set[Any],
    out: list[str],
) -> None:
    slots = (m.participant1_id, m.participant2_id)

    for pointer, name in ((m.next_winner_match_id, "winner"), (m.next_loser_match_id, "loser")):
        if pointer is not None and (pointer not in by_id or pointer == m.id):
            out.append(f"Match {m.id}: next_{name}_match_id {pointer} names no other match.")
    for pid in slots:
        if pid is not None and pid not in known:
            out.append(f"Match {m.id}: {pid!r} is not a participant of this bracket.")
    if slots[0] is not None and slots[0] == slots[1]:
        out.append(f"Match {m.id}: {slots[0]!r} is in both slots.")

    status, adv = m.status, m.advancement_type
    if status is MatchStatus.COMPLETED:
        if adv not in PLAYED_RESULTS:
            out.append(f"Match {m.id}: COMPLETED but advancement_type is {adv}.")
        elif adv in (AdvancementType.DRAW, AdvancementType.DOUBLE_FORFEIT):
            if m.winner_id is not None or m.loser_id is not None:
                out.append(f"Match {m.id}: a {adv.value} has a winner or loser.")
        else:
            if m.winner_id is None or m.winner_id not in slots:
                out.append(f"Match {m.id}: winner {m.winner_id!r} is not in the match.")
            elif m.loser_id is not None and m.loser_id != _other(m, m.winner_id):
                out.append(f"Match {m.id}: loser {m.loser_id!r} is not the winner's opponent.")
    elif status is MatchStatus.BYE:
        if adv is not AdvancementType.BYE:
            out.append(f"Match {m.id}: BYE but advancement_type is {adv}.")
        if m.winner_id is not None and m.winner_id not in slots:
            out.append(f"Match {m.id}: bye winner {m.winner_id!r} is not in the match.")
        if m.loser_id is not None:
            out.append(f"Match {m.id}: a bye has a loser.")
    else:
        if m.winner_id is not None or m.loser_id is not None or adv is not None:
            out.append(f"Match {m.id}: {status.value} but carries a result.")
        if status is MatchStatus.READY and None in slots:
            out.append(f"Match {m.id}: READY with an empty slot.")
        if status is MatchStatus.PENDING_CHOICE and bracket.format != "gauntlet":
            out.append(f"Match {m.id}: PENDING_CHOICE outside a gauntlet.")

    _check_games(m, draws_allowed(bracket), out)

    if status in _SETTLED:
        for value, pointer, name in (
            (m.winner_id, m.next_winner_match_id, "winner"),
            (m.loser_id, m.next_loser_match_id, "loser"),
        ):
            if value is None or pointer is None or pointer not in by_id:
                continue
            if value in withdrawn:
                continue  # substitute() hands a leaver's next slot to their replacement
            target = by_id[pointer]
            if value not in (target.participant1_id, target.participant2_id):
                out.append(
                    f"Match {m.id}: {name} {value!r} never reached match {pointer}."
                )


def _other(m: Match, pid: Any) -> Any:
    return m.participant2_id if pid == m.participant1_id else m.participant1_id


def _check_games(m: Match, draws: bool, out: list[str]) -> None:
    most = m.best_of
    if len(m.games) > most:  # level at full length: one deciding game
        w1, w2 = m.series_score
        most += m.play_all and not draws and abs(w1 - w2) == 1
    if len(m.game_plan) > most:
        out.append(f"Match {m.id}: {len(m.game_plan)} planned games in a best-of-{m.best_of}.")
    if not m.games:
        return
    numbers = [g.number for g in m.games]
    if numbers != list(range(1, len(numbers) + 1)):
        out.append(f"Match {m.id}: games are numbered {numbers}, not 1..{len(numbers)}.")
    if len(m.games) > most:
        out.append(f"Match {m.id}: {len(m.games)} games logged in a best-of-{m.best_of}.")
    slots = (m.participant1_id, m.participant2_id)
    for g in m.games:
        if g.winner_id is not None and g.winner_id not in slots:
            out.append(f"Match {m.id}: game {g.number} winner {g.winner_id!r} is not in the match.")
    if m.status is MatchStatus.READY and series_over(m, draws):
        w1, w2 = m.series_score
        out.append(f"Match {m.id}: the series is decided ({w1}-{w2}) but the match is READY.")


def _check_feeders(bracket: Bracket, by_id: dict[int, Match], out: list[str]) -> None:
    """Every occupant of a fed slot was delivered there by a feeder (or seated at generation).

    The converse of the winner-reached-the-next-match check: a participant left behind in a slot
    after an unwind cleared the result that put them there is exactly the corruption a copy cannot
    catch.
    """
    withdrawn = {p.id for p in bracket.participants if p.withdrawn}
    feeders: dict[int, list[Match]] = {}
    for m in bracket.matches:
        for pointer in (m.next_winner_match_id, m.next_loser_match_id):
            if pointer in by_id:
                feeders.setdefault(pointer, []).append(m)
    for mid, sources in feeders.items():
        target = by_id[mid]
        if target.participant1_id is None and target.participant2_id is None:
            continue  # nobody to account for
        if target.is_grand_final_reset:
            continue
        delivered: list[Any] = []
        for s in sources:
            if s.status not in _SETTLED:
                continue
            if s.next_winner_match_id == mid and s.winner_id is not None:
                delivered.append(s.winner_id)
            if s.next_loser_match_id == mid and s.loser_id is not None:
                delivered.append(s.loser_id)
        slots = (target.participant1_id, target.participant2_id)
        seated = max(0, 2 - len(sources))  # slots filled at generation, not by a feeder
        # A withdrawn participant delivered here may have been substituted: the replacement
        # holds the slot they earned.
        handed_over = sum(1 for pid in delivered if pid in withdrawn and pid not in slots)
        unexplained = [pid for pid in slots if pid is not None and pid not in delivered]
        if len(unexplained) > seated + handed_over:
            out.append(
                f"Match {mid}: {unexplained} sit in slots no settled feeder delivered them to."
            )
    reset = next((m for m in bracket.matches if m.is_grand_final_reset), None)
    if reset is not None and reset.status in (MatchStatus.READY, MatchStatus.COMPLETED):
        first = next(
            (
                m
                for m in bracket.matches
                if m.bracket_side is BracketSide.GRAND_FINAL and m.round_number == 1
            ),
            None,
        )
        if first is None or first.status is not MatchStatus.COMPLETED:
            out.append(f"Match {reset.id}: the reset is live but the first set is not complete.")


def _check_one_match_per_round(bracket: Bracket, out: list[str]) -> None:
    """Nobody is scheduled twice in one round (or more often than their league's calendar allows).

    In an elimination bracket this holds for every match. In a standings format it is checked
    for the matches still to be played: a substitute who returns takes over the leaver's
    remaining fixtures, which can sit in a round where they already played one of their own.
    """
    elimination = bracket.format not in STANDINGS_FORMATS
    limit = round_limit(bracket)
    seen: dict[tuple[BracketSide, int], Counter[Any]] = {}
    for m in bracket.matches:
        if m.status is MatchStatus.NOT_NEEDED:
            continue
        if not elimination and m.status in _SETTLED:
            continue
        taken = seen.setdefault((m.bracket_side, m.round_number), Counter())
        for pid in (m.participant1_id, m.participant2_id):
            if pid is None:
                continue
            taken[pid] += 1
            if limit is not None and taken[pid] > limit:
                often = "twice" if limit == 1 else f"more than {limit} times"
                out.append(
                    f"{pid!r} plays {often} in {m.bracket_side.value} round {m.round_number} "
                    f"(match {m.id})."
                )


def _check_state(bracket: Bracket, out: list[str]) -> None:
    if bracket.state is BracketState.DRAFT:
        played = [m.id for m in bracket.matches if m.advancement_type in PLAYED_RESULTS]
        if played:
            out.append(f"A DRAFT bracket has results on matches {sorted(played)}.")
        return
    for mid, _ in bracket.config.get("ended", {}).get("open", []):
        m = next((x for x in bracket.matches if x.id == mid), None)
        closed = m is not None and (
            m.status is MatchStatus.NOT_NEEDED or m.advancement_type is AdvancementType.FORFEIT
        )
        if not closed:
            out.append(f"Match {mid} was closed when the bracket was ended, but is open.")
    complete = is_complete(bracket)
    if complete and bracket.state is not BracketState.COMPLETE:
        out.append("Every match is settled but the bracket is not COMPLETE.")
    if not complete and bracket.state is BracketState.COMPLETE:
        out.append("The bracket is COMPLETE but a match is still to be played.")


def _check_history(bracket: Bracket, out: list[str]) -> None:
    # The loaded history may be partial (a board saved without it, then given back only the events
    # an operation needs), so the rule is: strictly increasing, each within 1..seq.
    seqs = [e.seq for e in bracket.events]
    rising = all(a < b for a, b in zip(seqs, seqs[1:], strict=False))
    if not rising or (seqs and (seqs[0] < 1 or seqs[-1] > bracket.seq)):
        out.append(
            f"History sequence numbers are {seqs}, not rising within 1..{bracket.seq} "
            "(the bracket's seq)."
        )


def _check_divisions(bracket: Bracket, out: list[str]) -> None:
    rosters = bracket.config.get("divisions") if bracket.format == "league" else None
    if not rosters:
        return
    listed = [pid for roster in rosters for pid in roster]
    ids = [p.id for p in bracket.participants]
    if sorted(listed, key=repr) != sorted(ids, key=repr):
        out.append("The division rosters do not list every participant exactly once.")
