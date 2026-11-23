"""Run the NBA engine's existing settlement function with verified finals on stdin."""
import json
import os
import sys
from pathlib import Path
root = Path(os.environ.get('ODIN_NBA_ROOT', str(Path.home() / '.local/share/odin-lineforge-nba')))
sys.path.insert(0, str(root / 'app'))
from odin_nba import learning
finals = json.load(sys.stdin)
con = learning.connect(root / 'data' / 'nba_ledger.sqlite3')
try:
    print(json.dumps(learning.settle(con, finals)))
finally:
    con.close()
