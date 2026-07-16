from __future__ import annotations

from .base import BaseFormat
from .double_elim import double_elim_survivor_options, generate_double_elim
from .gauntlet import generate_gauntlet
from .league import (
    Fixture,
    Matchweek,
    division_standings,
    generate_league,
    league_divisions,
    league_schedule,
    with_fixtures,
)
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
    "BaseFormat",
    "Fixture",
    "Matchweek",
    "SwissEditImpact",
    "advance_swiss_round",
    "edit_swiss_result",
    "swiss_edit_impact",
    "unwind_swiss_game",
    "unwind_swiss_result",
    "division_standings",
    "double_elim_survivor_options",
    "generate_double_elim",
    "generate_gauntlet",
    "generate_league",
    "league_divisions",
    "league_schedule",
    "with_fixtures",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss",
]
