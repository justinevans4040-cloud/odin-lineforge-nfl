"""Known free/public sources. Availability/terms can change; adapters fail closed."""
FREE_SOURCE_REGISTRY = {
    'nflverse': {'tier':'free','capabilities':{'play_by_play','schedules','results','rosters','snap_counts','next_gen','surface_roof','officials','depth_charts','player_stats','team_stats'},'adapter':'implemented'},
    'nfl_official': {'tier':'public','capabilities':{'schedules','results','injuries','news'},'adapter':'registry'},
    'nws': {'tier':'free','capabilities':{'weather'},'adapter':'implemented'},
    'noaa_cdo': {'tier':'free','capabilities':{'weather','historical_weather'},'adapter':'registry'},
    'open_meteo': {'tier':'free','capabilities':{'weather','historical_weather'},'adapter':'implemented'},
    'the_odds_api': {'tier':'free','capabilities':{'odds'},'adapter':'implemented','env':'ODDS_API_KEY'},
    'api_sports_nfl': {'tier':'free','capabilities':{'schedules','results','player_stats','team_stats','injuries','odds'},'adapter':'registry','env':'API_SPORTS_KEY'},
    'odds_api_io': {'tier':'free','capabilities':{'odds'},'adapter':'registry','env':'ODDS_API_IO_KEY'},
    'sportsgameodds': {'tier':'free','capabilities':{'odds','scores','player_stats','team_stats'},'adapter':'registry','env':'SPORTSGAMEODDS_KEY'},
    'gdelt': {'tier':'public','capabilities':{'news'},'adapter':'implemented'},
    'the_news_api': {'tier':'free','capabilities':{'news'},'adapter':'registry','env':'THE_NEWS_API_KEY'},
    'newsdata_io': {'tier':'free','capabilities':{'news'},'adapter':'registry','env':'NEWSDATA_KEY'},
    'newsapi_org': {'tier':'development_free','capabilities':{'news'},'adapter':'registry','env':'NEWSAPI_KEY'},
}
