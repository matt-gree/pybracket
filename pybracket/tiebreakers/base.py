from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from ..models.enums import REAL_RESULTS, AdvancementType, ByeCredit, MatchStatus
from ..models.match import Match
from ..models.points import PointsSystem

__all__ = ["StandingsContext", "Tiebreaker", "RelationalTiebreaker"]


class StandingsContext:
    """Precomputed win/loss/opponent data plus stat accumulation for a group of participants.

    Built-in derived inputs (``wins``/``losses`` at match level, ``games_won``/``games_lost``
    from the per-game logs) and caller stat inputs (``stat_for``/``stat_against``/``count``)
    are accumulated from each participant's completed matches and games. ``stat_for``/
    ``stat_against`` are keyed by participant id then stat name; ``count`` is the number of
    games (or, for match-level results, matches) a participant played — the denominator for
    per-game averages. Everything is re-derived from the matches, so edits self-correct.

    ``bye_scores_win`` is the format's call: Swiss scores a bye as a win (FIDE full-point
    bye; MTG scores it 2-0) so the recipient is not punished for the field being odd, while a
    round-robin bye is the circle method's rest slot and an elimination bye is seed placement —
    neither a win. A scored bye still appends no opponent, so opponent-derived tiebreaks
    (Buchholz, head-to-head) never see it.
    """

    def __init__(
        self,
        matches: list[Match],
        participant_ids: list[Any],
        points_system: PointsSystem | None = None,
        bye_scores_win: bool = False,
    ) -> None:
        self.participant_ids = list(participant_ids)
        self.points_system = points_system
        self.bye_scores_win = bye_scores_win
        self.wins: dict[Any, int] = dict.fromkeys(participant_ids, 0)
        self.losses: dict[Any, int] = dict.fromkeys(participant_ids, 0)
        self.draws: dict[Any, int] = dict.fromkeys(participant_ids, 0)
        self.opponents: dict[Any, list[Any]] = {pid: [] for pid in participant_ids}
        # Per opponent: net record (wins minus losses), and wins alone.
        self.head_to_head: dict[Any, dict[Any, int]] = {pid: {} for pid in participant_ids}
        self.wins_over: dict[Any, dict[Any, int]] = {pid: {} for pid in participant_ids}
        self.adv_counts: dict[Any, dict[AdvancementType, int]] = {
            pid: {} for pid in participant_ids
        }
        self.games_won: dict[Any, int] = dict.fromkeys(participant_ids, 0)
        self.games_lost: dict[Any, int] = dict.fromkeys(participant_ids, 0)
        self.count: dict[Any, int] = dict.fromkeys(participant_ids, 0)
        self.stat_for: dict[Any, dict[str, float]] = {pid: {} for pid in participant_ids}
        self.stat_against: dict[Any, dict[str, float]] = {pid: {} for pid in participant_ids}
        self._ingest(matches)
        self.points: dict[Any, float] = {
            pid: points_system.points_for(self.wins[pid], self.draws[pid], self.losses[pid])
            for pid in participant_ids
        } if points_system is not None else dict.fromkeys(participant_ids, 0.0)

    def matches_played(self, pid: Any) -> int:
        """Matches with a result, byes that scored included."""
        return self.wins[pid] + self.losses[pid] + self.draws[pid]

    def _bump_adv(self, pid: Any, adv: AdvancementType) -> None:
        counts = self.adv_counts[pid]
        counts[adv] = counts.get(adv, 0) + 1

    def _ingest(self, matches: list[Match]) -> None:
        known = set(self.participant_ids)
        for m in matches:
            if m.status is MatchStatus.BYE and m.winner_id in known:
                # An awarded bye carries its own credit; a structural bye scores the
                # format's default (Swiss: a win; round robin / elimination: nothing).
                if m.bye_credit is not None:
                    if m.bye_credit is ByeCredit.WIN:
                        self.wins[m.winner_id] += 1
                    elif m.bye_credit is ByeCredit.DRAW:
                        self.draws[m.winner_id] += 1
                elif self.bye_scores_win:
                    self.wins[m.winner_id] += 1
                self._bump_adv(m.winner_id, AdvancementType.BYE)
                continue
            if m.status is not MatchStatus.COMPLETED:
                continue
            adv = m.advancement_type
            if adv is AdvancementType.DRAW:
                self._ingest_draw(m, known)
                continue
            if adv is AdvancementType.DOUBLE_FORFEIT:
                for pid in {m.participant1_id, m.participant2_id} & known:
                    self.losses[pid] += 1
                    self._bump_adv(pid, adv)
                self._accumulate(m, known)
                continue
            if adv not in REAL_RESULTS or adv is None:
                continue
            winner, loser = m.winner_id, m.loser_id
            if winner in known:
                self.wins[winner] += 1
                self._bump_adv(winner, adv)
                if loser is not None:
                    self.opponents[winner].append(loser)
                    self.head_to_head[winner][loser] = (
                        self.head_to_head[winner].get(loser, 0) + 1
                    )
                    self.wins_over[winner][loser] = self.wins_over[winner].get(loser, 0) + 1
            if loser in known:
                self.losses[loser] += 1
                if winner is not None:
                    self.opponents[loser].append(winner)
                    self.head_to_head[loser][winner] = (
                        self.head_to_head[loser].get(winner, 0) - 1
                    )
            self._accumulate(m, known)

    def _ingest_draw(self, m: Match, known: set[Any]) -> None:
        """A drawn match: both participants drew and faced each other; no winner/loser."""
        p1, p2 = m.participant1_id, m.participant2_id
        for pid, opp in ((p1, p2), (p2, p1)):
            if pid in known:
                self.draws[pid] += 1
                self._bump_adv(pid, AdvancementType.DRAW)
                if opp is not None:
                    self.opponents[pid].append(opp)
        self._accumulate(m, known)

    def _accumulate(self, m: Match, known: set[Any]) -> None:
        """Sum game records and stat contributions for a completed match (in place)."""
        p1, p2 = m.participant1_id, m.participant2_id
        present = [pid for pid in (p1, p2) if pid in known]
        if m.games:
            for g in m.games:
                if g.winner_id is not None and g.winner_id in known:
                    self.games_won[g.winner_id] += 1
                if g.loser_id is not None and g.loser_id in known:
                    self.games_lost[g.loser_id] += 1
                for pid in present:
                    self.count[pid] += 1
                self._add_stats(g.stats, p1, p2, known)
        else:
            # A match reported match-level (report_result): one unit, stats on Match.stats.
            for pid in present:
                self.count[pid] += 1
            self._add_stats(m.stats, p1, p2, known)

    def _add_stats(
        self, stats: dict[str, dict[Any, float]], p1: Any, p2: Any, known: set[Any]
    ) -> None:
        """Fold a per-id stat dict into stat_for/stat_against for the two participants."""
        for name, vals in stats.items():
            v1 = float(vals.get(p1, 0.0))
            v2 = float(vals.get(p2, 0.0))
            if p1 in known:
                self.stat_for[p1][name] = self.stat_for[p1].get(name, 0.0) + v1
                self.stat_against[p1][name] = self.stat_against[p1].get(name, 0.0) + v2
            if p2 in known:
                self.stat_for[p2][name] = self.stat_for[p2].get(name, 0.0) + v2
                self.stat_against[p2][name] = self.stat_against[p2].get(name, 0.0) + v1


@runtime_checkable
class Tiebreaker(Protocol):
    """A tiebreaker produces a comparable score per participant (higher is better)."""

    @property
    def name(self) -> str: ...

    def score(self, participant_id: Any, ctx: StandingsContext) -> float: ...

    def to_spec(self) -> dict[str, Any]: ...


@runtime_checkable
class RelationalTiebreaker(Tiebreaker, Protocol):
    """A tiebreaker that ranks a *tied cohort* by their mutual results (head-to-head, mini-league).

    Relational tiebreakers contribute no scalar sort-key term — their answer depends on which
    participants are tied. They run as terminal cohort reorders: ``cohort_value`` ranks each
    member within the given tied ``cohort``, higher is better.
    """

    def cohort_value(
        self,
        participant_id: Any,
        cohort: set[Any],
        ctx: StandingsContext,
    ) -> float: ...
