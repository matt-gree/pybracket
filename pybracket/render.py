"""A bracket as text, for a terminal, a log, a chat message or an agent.

Eliminations and gauntlets are drawn as trees and standings formats as tables, each followed by
what can be played now. Meant for reading: parse ``bracket_to_dict`` instead.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .advancement.placement import still_in
from .advancement.queries import get_ready_matches, get_winner, is_complete
from .formats.league import division_standings, league_divisions
from .models.bracket import Bracket
from .models.enums import STANDINGS_FORMATS, AdvancementType, BracketSide, MatchStatus
from .models.match import Match
from .models.standing import Standing
from .models.tournament import Tournament
from .tiebreakers.standings import get_standings

__all__ = ["render"]

_NAME_WIDTH = 20
_SIDES = (BracketSide.WINNERS, BracketSide.LOSERS)
_READY_SHOWN = 8


def render(what: Bracket | Tournament) -> str:
    """Draw a bracket, or every phase of a tournament, as plain text.

    ``print(bracket)`` does the same. ``#5`` is match 5, the id ``report_result`` takes.
    """
    if isinstance(what, Tournament):
        return "\n\n".join(_phase_text(what))
    names = {p.id: _short(p.name) for p in what.participants}
    title = what.format.replace("_", " ")
    played = sum(m.status is MatchStatus.COMPLETED for m in what.matches)
    ended = what.config.get("ended")
    state = what.state.value if ended is None else "ended early"
    if ended is not None and ended["settle"] != "total":
        state += f" ({ended['settle'].replace('_', ' ')})"
    blocks = [f"{title} · {len(what.participants)} players · {state} · {played} played"]
    blocks += _tables(what, names) if what.format in STANDINGS_FORMATS else _trees(what, names)
    blocks.append(_footer(what, names))
    return "\n\n".join(block.rstrip() for block in blocks if block)


def _phase_text(t: Tournament) -> Iterable[str]:
    for phase in t.phases:
        yield f"== {phase.id} =="
        if not phase.brackets:
            yield f"{phase.format.replace('_', ' ')} · not drafted yet"
        for i, bracket in enumerate(phase.brackets):
            heading = f"-- group {i} --\n" if len(phase.brackets) > 1 else ""
            yield heading + render(bracket)


def _short(name: str) -> str:
    return name if len(name) <= _NAME_WIDTH else name[: _NAME_WIDTH - 1] + "…"


def _versus(m: Match, names: dict[Any, str], awaiting: list[str] | None = None) -> str:
    waiting = iter(awaiting or [])
    a, b = (
        names.get(pid, "?") if pid is not None else next(waiting, "TBD")
        for pid in (m.participant1_id, m.participant2_id)
    )
    if m.status is MatchStatus.BYE:
        return f"#{m.id} {names.get(m.winner_id, 'nobody')} has a bye"
    score = "{}-{}".format(*m.series_score) if m.games else "vs"
    result = ""
    if m.winner_id is not None:
        result = f" → {names.get(m.winner_id, '?')}" + (f" ({m.how_decided})" if m.how_decided else "")
    elif m.status is MatchStatus.COMPLETED:
        both_out = m.advancement_type is AdvancementType.DOUBLE_FORFEIT
        result = " → both forfeit" if both_out else " → draw"
    elif m.status is MatchStatus.NOT_NEEDED:
        result = " (not needed)"
    return f"#{m.id} {a} {score} {b}{result}"


def _footer(b: Bracket, names: dict[Any, str]) -> str:
    champion = get_winner(b)
    if champion is not None:
        return f"Winner: {_short(champion.name)}"
    if "ended" in b.config and b.format not in STANDINGS_FORMATS:
        alive = ", ".join(names[pid] for pid in still_in(b))
        return "No winner." + (f" Still in: {alive}" if alive else "")
    if is_complete(b):
        nobody = b.format not in STANDINGS_FORMATS and not b.config.get("truncated_to")
        return "No winner." if nobody else "Complete"
    choices = [m for m in b.matches if m.status is MatchStatus.PENDING_CHOICE]
    if choices:
        m = choices[0]
        pool = " or ".join(names.get(pid, "?") for pid in m.metadata.get("choice_pool", []))
        return f"Waiting for {names.get(m.participant1_id, '?')} to choose {pool} (#{m.id})"
    ready = get_ready_matches(b)
    if not ready:
        return "Ready: nothing" + (
            ", the next Swiss round needs pairing" if b.format == "swiss" else ""
        )
    listed = ", ".join(_versus(m, names) for m in ready[:_READY_SHOWN])
    more = f", and {len(ready) - _READY_SHOWN} more" if len(ready) > _READY_SHOWN else ""
    return f"Ready: {listed}{more}"


# --------------------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------------------


def _tables(b: Bracket, names: dict[Any, str]) -> list[str]:
    divisions = league_divisions(b) if b.format == "league" else []
    if len(divisions) > 1:
        out = [
            f"Division {d}\n{_table(b, division_standings(b, d), names)}"
            for d in range(len(divisions))
        ]
    else:
        out = [_table(b, get_standings(b), names)]
    current = next((r for r in b.rounds if _is_open(b, set(r.match_ids))), None)
    if current is not None:
        ids = set(current.match_ids)
        lines = [f"  {_versus(m, names)}" for m in b.matches if m.id in ids]
        out.append("\n".join([current.name, *lines]))
    return out


def _is_open(b: Bracket, ids: set[int]) -> bool:
    return any(m.id in ids and m.status is MatchStatus.READY for m in b.matches)


def _table(b: Bracket, standings: list[Standing], names: dict[Any, str]) -> str:
    draws, points = any(s.draws for s in standings), "points_system" in b.config
    rows = [["", "", "W", "L", *(["D"] if draws else []), *(["Pts"] if points else [])]]
    for s in standings:
        name = names.get(s.participant_id, "?") + (" (out)" if s.withdrawn else "")
        name += " (no-show)" if s.no_show else ""
        name += f" ({s.adjustment:+g})" if s.adjustment else ""
        row = [str(s.rank), name, str(s.wins), str(s.losses)]
        rows.append(row + ([str(s.draws)] if draws else []) + ([f"{s.points:g}"] if points else []))
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(
            cell.ljust(w) if i == 1 else cell.rjust(w)
            for i, (cell, w) in enumerate(zip(row, widths, strict=True))
        ).rstrip()
        for row in rows
    )


# --------------------------------------------------------------------------------------
# Trees
# --------------------------------------------------------------------------------------


def _trees(b: Bracket, names: dict[Any, str]) -> list[str]:
    out: list[str] = []
    for side in _SIDES:
        matches = [m for m in b.matches if m.bracket_side is side]
        extra = [m for m in matches if m.metadata.get("consolation")]
        if tree := _Tree(b, [m for m in matches if m not in extra], names).draw():
            out.append(tree)
        out += [f"Third place: {_versus(m, names)}" for m in extra]
    finals = [m for m in b.matches if m.bracket_side is BracketSide.GRAND_FINAL]
    for m in finals:
        if m.is_grand_final_reset and m.participant1_id is None:
            continue  # only happens if the losers-side finalist wins the first set
        awaiting = [
            f"winner of #{f.id}"
            for f in b.matches
            if f.next_winner_match_id == m.id and f.winner_id is None
        ]
        title = "Reset" if m.is_grand_final_reset else "Grand final"
        out.append(f"{title}: {_versus(m, names, awaiting)}")
    return out


class _Tree:
    """One side of a bracket on a character grid, a column per round.

    A match takes two rows, one per player, joined on the right; its winner's name sits on the row
    between them, which is one of the two rows of the match it feeds. A player who doesn't come
    from an earlier match on this side (a seed, a bye, a drop from the winners side) gets a fresh
    row, so every shape of bracket draws itself from the same rule.
    """

    def __init__(self, b: Bracket, matches: list[Match], names: dict[Any, str]) -> None:
        self.names = names
        self.matches = {m.id: m for m in matches}
        self.feeders: dict[int, list[Match]] = {m.id: [] for m in matches}
        self.drops: dict[int, list[int]] = {m.id: [] for m in matches}  # losers still to arrive
        for m in b.matches:
            settled = m.status in (MatchStatus.COMPLETED, MatchStatus.BYE)
            if m.next_loser_match_id in self.drops and not settled:
                self.drops[m.next_loser_match_id].append(m.id)
            if m.id in self.matches and m.next_winner_match_id in self.feeders:
                self.feeders[m.next_winner_match_id].append(m)
        self.rounds = sorted({m.round_number for m in matches})
        self.titles = {
            r.number: r.name
            for r in b.rounds
            if matches and r.bracket_side is matches[0].bracket_side
        }
        self.cells: list[tuple[int, int, str]] = []  # (row, round, name)
        self.joins: list[tuple[int, int, int, Match]] = []  # (top, middle, bottom, match)
        self.next_row = 0

    def draw(self) -> str:
        roots = [m for m in self.matches.values() if m.next_winner_match_id not in self.matches]
        if not roots:
            return ""
        for root in roots:
            self._place(root)
        return self._paint()

    def _place(self, m: Match) -> int:
        """Lay out a match and everything that feeds it. Returns the row its winner sits on."""
        feeders = self.feeders[m.id]
        fed = {f.winner_id for f in feeders if f.winner_id is not None}
        rows: list[int] = []
        seated = [p for p in (m.participant1_id, m.participant2_id) if p is not None and p not in fed]
        for i in range(2 - len(feeders)):
            known = i < len(seated)
            text = self.names.get(seated[i], "?") if known else self._awaited(m, i - len(seated))
            self.cells.append((self.next_row, m.round_number, text))
            rows.append(self.next_row)
            self.next_row += 2
        for f in feeders:
            row = self._place(f)
            self.cells.append((row, m.round_number, self.names.get(f.winner_id, "")))
            rows.append(row)
        top, bottom = min(rows), max(rows)
        middle = (top + bottom) // 2
        self.joins.append((top, middle, bottom, m))
        return middle

    def _awaited(self, m: Match, i: int) -> str:
        if m.status is MatchStatus.BYE:
            return "bye"
        drops = self.drops[m.id]
        return f"loser of #{drops[i]}" if i < len(drops) else "bye"

    def _paint(self) -> str:
        label = max(len(str(mid)) for mid in self.matches) + 4  # "├─#12 "
        width = {
            n: max([len(t) for _, r, t in self.cells if r == n] + [len(self.titles.get(n, "")) - label])
            for n in self.rounds
        }
        left, x = {}, 0
        for n in self.rounds:
            left[n] = x
            x += width[n] + 2 + label
        total = x + _NAME_WIDTH + 2
        grid = [[" "] * total for _ in range(self.next_row)]

        def write(row: int, col: int, text: str) -> None:
            grid[row][col : col + len(text)] = text

        starts = {(row, n) for row, n, _ in self.cells}
        for row, n, text in self.cells:
            write(row, left[n], (text + " " if text else "").ljust(width[n] + 1, "─"))
        for top, middle, bottom, m in self.joins:
            n = m.round_number
            bar = left[n] + width[n] + 1
            write(top, bar, "┐")
            write(bottom, bar, "┘")
            for row in range(top + 1, bottom):
                write(row, bar, "│")
            write(middle, bar, f"├─#{m.id} ")
            after = [r for r in self.rounds if r > n]
            if m.next_winner_match_id not in self.matches:
                write(middle, bar + label, self.names.get(m.winner_id, ""))
                continue
            for r in after:  # run the line on past any round the winner skips
                if (middle, r) in starts:
                    break
                write(middle, left[r], "─" * (width[r] + 2 + label))
        header = [" "] * total
        for n in self.rounds:
            title = self.titles.get(n, f"Round {n}")
            header[left[n] : left[n] + len(title)] = title
        return "\n".join("".join(line).rstrip() for line in [header, *grid])
