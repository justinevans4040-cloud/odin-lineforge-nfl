from __future__ import annotations

import csv
import gzip
import zipfile
from pathlib import Path
from typing import Iterable, TextIO


PBP_COLUMNS = {
    'game_id','season','week','posteam','defteam','epa','success','yards_gained',
    'qb_hit','sack','yardline_100','touchdown','pass','pass_attempt','qb_epa',
    'down','third_down_converted','fourth_down_converted','fourth_down_failed',
    'score_differential','qtr','no_huddle','interception','fumble_lost',
    'special_teams_play','play_type','surface','wind','temp',
}
PLAYER_USAGE_COLUMNS = {
    'player_id','position','position_group','season','week','game_id','team',
    'attempts','carries','targets','def_tackles_solo','def_tackle_assists',
    'def_sacks','def_qb_hits','def_interceptions','fg_att','pat_att',
}


class HistoricalResearchLoader:
    """Read Justin's recovered season-by-season NFL research archive locally."""

    def __init__(self, root: str | Path):
        self.root=Path(root)
        if not (self.root/'schedules/all_years/games.csv').is_file():
            raise FileNotFoundError(f'NFL research schedule not found under {self.root}')

    @staticmethod
    def _rows(handle: TextIO, *, columns: set[str] | None = None):
        reader=csv.DictReader(handle)
        if reader.fieldnames is None:
            return []
        if columns is None:
            return [dict(row) for row in reader]
        available=[name for name in reader.fieldnames if name in columns]
        return [{name:row.get(name) for name in available} for row in reader]

    def schedules(self, seasons=True):
        wanted=None if seasons is True else {int(x) for x in (seasons if isinstance(seasons,(list,tuple,set,range)) else [seasons])}
        with (self.root/'schedules/all_years/games.csv').open(newline='',encoding='utf-8-sig') as handle:
            rows=self._rows(handle)
        if wanted is None:
            return rows
        return [row for row in rows if row.get('season') and int(row['season']) in wanted]

    def _pbp_path(self, season: int) -> Path:
        directory=self.root/'pbp'/str(int(season))
        matches=sorted(directory.glob('play_by_play_*'))
        if not matches:
            raise FileNotFoundError(f'NFL research play-by-play missing for {season}')
        return matches[0]

    def _read_pbp(self, path: Path):
        if path.suffix=='.zip':
            with zipfile.ZipFile(path) as archive:
                names=[name for name in archive.namelist() if name.lower().endswith('.csv')]
                if not names:
                    raise ValueError(f'no CSV inside {path}')
                with archive.open(names[0]) as raw:
                    import io
                    with io.TextIOWrapper(raw,encoding='utf-8-sig',newline='') as handle:
                        return self._rows(handle,columns=PBP_COLUMNS)
        if path.suffix=='.gz':
            with gzip.open(path,'rt',encoding='utf-8-sig',newline='') as handle:
                return self._rows(handle,columns=PBP_COLUMNS)
        with path.open(newline='',encoding='utf-8-sig') as handle:
            return self._rows(handle,columns=PBP_COLUMNS)

    def play_by_play(self, seasons: Iterable[int] | int | None = None):
        if seasons is None:
            years=sorted(int(path.name) for path in (self.root/'pbp').iterdir() if path.is_dir() and path.name.isdigit())
        elif isinstance(seasons,(list,tuple,set,range)):
            years=sorted({int(x) for x in seasons})
        else:
            years=[int(seasons)]
        rows=[]
        for season in years:
            rows.extend(self._read_pbp(self._pbp_path(season)))
        return rows

    def injuries(self, seasons: Iterable[int] | int | None = None):
        if seasons is None:
            years=sorted(int(path.name) for path in (self.root/'injuries').iterdir() if path.is_dir() and path.name.isdigit())
        elif isinstance(seasons,(list,tuple,set,range)):
            years=sorted({int(x) for x in seasons})
        else:
            years=[int(seasons)]
        rows=[]
        for season in years:
            directory=self.root/'injuries'/str(season)
            matches=sorted(directory.glob('injuries_*.csv')) if directory.is_dir() else []
            if not matches:
                continue
            with matches[0].open(newline='',encoding='utf-8-sig') as handle:
                rows.extend(self._rows(handle))
        return rows

    def player_stats(self, seasons: Iterable[int] | int | None = None):
        if seasons is None:
            years=sorted(int(path.name) for path in (self.root/'stats_player').iterdir() if path.is_dir() and path.name.isdigit())
        elif isinstance(seasons,(list,tuple,set,range)):
            years=sorted({int(x) for x in seasons})
        else:
            years=[int(seasons)]
        rows=[]
        for season in years:
            directory=self.root/'stats_player'/str(season)
            matches=sorted(directory.glob('stats_player_week_*.csv')) if directory.is_dir() else []
            if not matches:
                continue
            with matches[0].open(newline='',encoding='utf-8-sig') as handle:
                rows.extend(self._rows(handle,columns=PLAYER_USAGE_COLUMNS))
        return rows
