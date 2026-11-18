from __future__ import annotations


class NflverseLoader:
    """Lazy adapter around nflreadpy so ODIN can run without the optional data extra."""
    @staticmethod
    def _module():
        try:
            import nflreadpy as nfl
        except ImportError as exc:
            raise RuntimeError('Install ODIN with the data extra: pip install -e .[data]') from exc
        return nfl

    def schedules(self, seasons=True):
        return self._module().load_schedules(seasons=seasons)

    def play_by_play(self, seasons=None):
        return self._module().load_pbp(seasons=seasons)

    def rosters(self, seasons=None):
        return self._module().load_rosters(seasons=seasons)

    def weekly_rosters(self, seasons=None):
        return self._module().load_rosters_weekly(seasons=seasons)

    def snap_counts(self, seasons=None):
        return self._module().load_snap_counts(seasons=seasons)

    def player_stats(self, seasons=None, summary_level='week'):
        return self._module().load_player_stats(seasons=seasons, summary_level=summary_level)

    def players(self):
        return self._module().load_players()

    def nextgen(self, seasons=None, stat_type='passing'):
        return self._module().load_nextgen_stats(seasons=seasons, stat_type=stat_type)

    def ftn_charting(self, seasons=None):
        return self._module().load_ftn_charting(seasons=seasons)
    def team_stats(self, seasons=None, summary_level='week'):
        return self._module().load_team_stats(seasons=seasons, summary_level=summary_level)

    def trades(self, seasons=None):
        # nflreadpy.load_trades() takes no season filter; filter here.
        frame = self._module().load_trades()
        if seasons is None:
            return frame
        wanted = {int(s) for s in (seasons if isinstance(seasons, (list, tuple, set)) else [seasons])}
        try:
            import polars as pl
            return frame.filter(pl.col('season').is_in(sorted(wanted)))
        except Exception:
            rows = frame.to_dicts() if hasattr(frame, 'to_dicts') else list(frame)
            return [r for r in rows if int(r.get('season') or 0) in wanted]

    def injuries(self, seasons=None):
        return self._module().load_injuries(seasons=seasons)

    def depth_charts(self, seasons=None):
        return self._module().load_depth_charts(seasons=seasons)

    def participation(self, seasons=None):
        return self._module().load_participation(seasons=seasons)

    def pfr_defense(self, seasons=None):
        return self._module().load_pfr_advstats(
            seasons=seasons, stat_type='def', summary_level='week')

    def fantasy_opportunity(self, seasons=None):
        return self._module().load_ff_opportunity(
            seasons=seasons, stat_type='weekly')
