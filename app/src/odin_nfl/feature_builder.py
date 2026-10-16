from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence
from .domain import Game
from .features import FeatureSnapshot


@dataclass(frozen=True)
class TeamState:
    team_strength: float = 0.0
    offense: float = 0.0
    defense: float = 0.0
    special_teams: float = 0.0
    qb: float = 0.0
    success_rate: float = 0.0
    explosive_rate: float = 0.0
    pressure_rate: float = 0.0
    red_zone: float = 0.0
    turnover_regression: float = 0.0
    pace: float = 0.0
    coaching: float = 0.0
    ol_continuity: float = 0.0
    skill_availability: float = 0.0
    third_down: float = 0.0
    fourth_down: float = 0.0
    field_position: float = 0.0
    early_down: float = 0.0
    neutral_pass_rate: float = 0.0
    surface_sensitivity: float = 0.0
    weather_sensitivity: float = 0.0
    recent_form: float = 0.0
    long_term_form: float = 0.0


@dataclass(frozen=True)
class GameContext:
    home_field: float = 1.0
    home_rest: float = 7.0
    away_rest: float = 7.0
    home_travel_miles: float = 0.0
    away_travel_miles: float = 0.0
    time_zones_crossed: float = 0.0
    temperature_f: float | None = None
    wind_mph: float | None = None
    precip_probability: float | None = None
    roof: str = ''
    surface: str = ''
    altitude_ft: float = 0.0
    home_injury_impact: float = 0.0
    away_injury_impact: float = 0.0
    home_defense_injury_impact: float = 0.0
    away_defense_injury_impact: float = 0.0
    home_news_availability: float = 0.0
    away_news_availability: float = 0.0


class PregameFeatureBuilder:
    def _weather_scoring(self, context: GameContext) -> float:
        if context.roof.lower() in {'dome','closed'}:
            return 0.0
        score=0.0
        wind=context.wind_mph or 0.0
        precip=context.precip_probability or 0.0
        temp=context.temperature_f
        if wind > 12:
            score -= min((wind-12)/20.0,1.0)*0.35
        score -= min(max(precip,0.0),1.0)*0.20
        if temp is not None and temp < 32:
            score -= min((32-temp)/30.0,1.0)*0.15
        return score

    def build(self, game: Game, observed_at: str, home: TeamState, away: TeamState, context: GameContext, sources: Sequence[str]) -> FeatureSnapshot:
        values: dict[str,float] = {}
        team_fields=(
            'team_strength','offense','defense','special_teams','qb','success_rate','explosive_rate','pressure_rate','red_zone',
            'turnover_regression','coaching','ol_continuity','skill_availability','third_down','fourth_down','field_position','early_down',
            'neutral_pass_rate','recent_form','long_term_form'
        )
        for name in team_fields:
            values[f'{name}_home']=float(getattr(home,name))
            values[f'{name}_away']=float(getattr(away,name))
        values['home_field']=float(context.home_field)
        values['rest_home']=(float(context.home_rest)-7.0)/7.0
        values['rest_away']=(float(context.away_rest)-7.0)/7.0
        values['travel_home']=-min(max(float(context.home_travel_miles),0.0)/3000.0,1.5)
        values['travel_away']=-min(max(float(context.away_travel_miles),0.0)/3000.0,1.5)-0.10*max(float(context.time_zones_crossed),0.0)
        values['injury_home']=float(context.home_injury_impact)+float(home.skill_availability)
        values['injury_away']=float(context.away_injury_impact)+float(away.skill_availability)
        values['defense_injury_home']=float(context.home_defense_injury_impact)
        values['defense_injury_away']=float(context.away_defense_injury_impact)
        values['news_availability_home']=float(context.home_news_availability)
        values['news_availability_away']=float(context.away_news_availability)
        values['pace']=(float(home.pace)+float(away.pace))/2.0
        values['explosive_scoring']=(float(home.explosive_rate)+float(away.explosive_rate))/2.0
        values['weather_scoring']=self._weather_scoring(context)
        values['temperature_f_scaled']=0.0 if context.temperature_f is None else (float(context.temperature_f)-60.0)/40.0
        values['wind_mph_scaled']=0.0 if context.wind_mph is None else float(context.wind_mph)/25.0
        values['precip_probability']=float(context.precip_probability or 0.0)
        values['altitude_scaled']=float(context.altitude_ft)/5280.0
        turf=1.0 if context.surface.lower() in {'turf','artificial','fieldturf','synthetic'} else 0.0
        values['surface_home']=turf*float(home.surface_sensitivity)
        values['surface_away']=turf*float(away.surface_sensitivity)
        outdoor=0.0 if context.roof.lower() in {'dome','closed'} else 1.0
        values['weather_interaction_home']=outdoor*float(home.weather_sensitivity)*values['weather_scoring']
        values['weather_interaction_away']=outdoor*float(away.weather_sensitivity)*values['weather_scoring']
        # Offense/pass-protection versus opponent pressure interaction.
        values['pressure_matchup_home']=float(home.ol_continuity)-float(away.pressure_rate)
        values['pressure_matchup_away']=float(away.ol_continuity)-float(home.pressure_rate)
        values['matchup_home']=(float(home.offense)-float(away.defense))+(float(home.success_rate)-float(away.success_rate))*0.5
        values['matchup_away']=(float(away.offense)-float(home.defense))+(float(away.success_rate)-float(home.success_rate))*0.5
        values['coaching_home']=float(home.coaching)
        values['coaching_away']=float(away.coaching)
        missing=[]
        if context.temperature_f is None: missing.append('temperature_f')
        if context.wind_mph is None: missing.append('wind_mph')
        if context.precip_probability is None: missing.append('precip_probability')
        return FeatureSnapshot.create(game.game_id,observed_at,values,missing,sources)
