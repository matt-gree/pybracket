"""Playing a whole event in one call: for simulations, demos and tests."""

from __future__ import annotations

import copy
from collections.abc import Callable

from .advancement.engine import Edit, record_choice, record_game, record_result, resolve_choice
from .advancement.queries import get_ready_matches, is_complete
from .errors import BracketStateError, InvalidResultError
from .events import record
from .formats.swiss import advance_swiss_round
from .models.bracket import Bracket
from .models.enums import BracketState, MatchStatus
from .models.participant import Participant

__all__ = ["Pick", "play_out"]

# Who wins when these two meet: one of them, or None for a draw.
Pick = Callable[[Participant, Participant], "Participant | None"]


def better_seed(a: Participant, b: Participant) -> Participant:
    return a if a.seed <= b.seed else b


def play_out(bracket: Bracket, pick: Pick = better_seed) -> Bracket:
    """Play every remaining match, returning the finished bracket.

    ``pick(a, b)`` gets the two :class:`Participant` objects and returns the winner, or ``None``
    for a draw where draws are enabled. By default the better seed always wins::

        champion = pb.get_winner(pb.play_out(bracket))
        pb.play_out(bracket, lambda a, b: random.choice((a, b)))

    Swiss rounds are paired as they come up, a gauntlet's top seat chooses the worst seed on
    offer, and a series already under way continues game by game from its score. The result and its
    history are what reporting each match yourself would give, without copying the board each time.
    """
    if bracket.state is BracketState.DRAFT:
        raise BracketStateError("This bracket is still a DRAFT; publish it before playing it out.")
    b = copy.deepcopy(bracket)
    while not is_complete(b):
        edit = Edit(b)
        by_id = {p.id: p for p in b.participants}
        while ready := get_ready_matches(b):
            for m in ready:
                if m.status is not MatchStatus.READY:
                    continue
                winner = pick(by_id[m.participant1_id], by_id[m.participant2_id])
                if m.games:
                    if winner is None:
                        raise InvalidResultError(
                            f"Match {m.id} is a series under way, and a single game can't be drawn."
                        )
                    edit.game(m, winner.id)
                    record_game(b, m, winner.id)
                elif winner is None:
                    edit.report_draw(m.id)
                    record(b, "report_draw", target=m.id)
                else:
                    edit.report(m.id, winner.id)
                    record_result(b, m)
        edit.finish()
        choosing = next((m for m in b.matches if m.status is MatchStatus.PENDING_CHOICE), None)
        if choosing is not None:
            pool = [by_id[pid] for pid in choosing.metadata["choice_pool"]]
            chosen = max(pool, key=lambda p: p.seed).id
            resolve_choice(b, choosing, chosen)
            record_choice(b, choosing, chosen)
        elif not is_complete(b):
            if b.format != "swiss":
                raise BracketStateError("No match can be played, but the bracket is not complete.")
            b = advance_swiss_round(b)
    return b
