from __future__ import annotations

from .double_elim import double_elim_survivor_options, generate_double_elim
from .gauntlet import generate_gauntlet
from .league import (
    Fixture,
    ScheduledRound,
    conference_standings,
    division_standings,
    generate_league,
    league_conferences,
    league_divisions,
    league_places,
    league_schedule,
)
from .league_changes import next_season, postpone, reschedule, split_league
from .league_transforms import (
    with_best_of,
    with_calendar,
    with_cross_division,
    with_fixtures,
    with_home_away,
    with_matchups,
    with_points,
)
from .registry import generate
from .round_robin import generate_round_robin
from .single_elim import generate_single_elim
from .swiss import (
    SwissEditImpact,
    advance_swiss_round,
    edit_swiss_result,
    generate_swiss,
    swiss_edit_impact,
    unwind_swiss_game,
    unwind_swiss_result,
)

__all__ = [
    "Fixture",
    "ScheduledRound",
    "SwissEditImpact",
    "advance_swiss_round",
    "edit_swiss_result",
    "swiss_edit_impact",
    "unwind_swiss_game",
    "unwind_swiss_result",
    "conference_standings",
    "division_standings",
    "double_elim_survivor_options",
    "generate_double_elim",
    "generate_gauntlet",
    "generate_league",
    "league_conferences",
    "league_divisions",
    "league_places",
    "league_schedule",
    "with_fixtures",
    "with_home_away",
    "with_best_of",
    "with_calendar",
    "postpone",
    "reschedule",
    "split_league",
    "next_season",
    "with_matchups",
    "with_points",
    "with_cross_division",
    "generate",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss",
]
