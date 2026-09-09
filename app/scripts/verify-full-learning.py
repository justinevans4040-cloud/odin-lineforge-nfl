from __future__ import annotations

import json
import sqlite3
from pathlib import Path

root=Path.home()/'.local/share/odin-lineforge-nfl/data'
db_path=root/'data/odin_nfl.sqlite3'
reports=root/'data/reports'
pointer=json.loads((reports/'current-published.json').read_text(encoding='utf-8'))
report=json.loads(Path(pointer['report_json']).read_text(encoding='utf-8'))

assert pointer['season']==2026 and pointer['season_type']=='REG' and pointer['week']==1
assert report['mode']=='MARKET_PRICED'
assert report['core_model_version']=='nfl-core-baseline-0.3'
assert report['learning_applied'] is True
assert report['model_version']==f"{report['core_model_version']}+{report['learning_version']}"
assert len(report.get('games') or [])==16
assert report.get('straight_picks')
assert all(float(item['ev'])>0 for item in report['straight_picks'])
assert all(item['tier'] in {'ACTIONABLE','VALUE_LEAN'} for item in report['straight_picks'])
parlays=[ticket for ticket in (report.get('parlays') or {}).values() if ticket]
assert parlays
assert all(float(ticket['ev'])>0 for ticket in parlays)
assert all(ticket['quality'] in {'ACCEPTABLE','STRONG'} for ticket in parlays)
assert all(ticket['dependence_method']=='conservative_cross_game' for ticket in parlays)
labels=[item['label'] for item in report['straight_picks']]
labels.extend(leg['label'] for ticket in parlays for leg in ticket['legs'])
assert not any('_nj' in label.lower() or label.endswith(' NJ') for label in labels)

con=sqlite3.connect(db_path)
con.row_factory=sqlite3.Row
assert con.execute('PRAGMA quick_check').fetchone()[0]=='ok'
years=con.execute('''
    SELECT MIN(season),MAX(season),COUNT(DISTINCT season),COUNT(DISTINCT game_id)
    FROM games WHERE season BETWEEN 1999 AND 2025
''').fetchone()
assert tuple(years)==(1999,2025,27,6967)
active=con.execute("""
    SELECT version,artifact_json,metrics_json,training_rows,validation_rows
    FROM model_versions WHERE model_type='adaptive_factor' AND status='active'
""").fetchall()
assert len(active)==1
row=active[0]
assert row['version']==report['learning_version']
assert int(row['training_rows'])==6967
artifact=json.loads(row['artifact_json'])
metrics=json.loads(row['metrics_json'])
assert artifact['base_version']=='nfl-core-baseline-0.3'
assert artifact['margin_alpha']>0 and artifact['total_alpha']>0
assert artifact['factor_memory']['margin']['injury']['nonzero_samples']>4000
assert metrics['adaptive_margin_mae']<metrics['baseline_margin_mae']
assert metrics['adaptive_total_mae']<metrics['baseline_total_mae']
assert metrics['adaptive_brier']<metrics['baseline_brier']
con.close()

print(
    'FULL_LEARNING_AUDIT PASS '
    f"history={years[0]}-{years[1]} seasons={years[2]} games={years[3]} "
    f"learning={row['version']} straights={len(report['straight_picks'])} "
    f"parlays={len(parlays)}"
)
