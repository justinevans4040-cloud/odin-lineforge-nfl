from __future__ import annotations

import re

# Forward-facing labels are brand-only. Never show state suffixes (NJ/NY/NV/…).
_STATE_SUFFIXES = (
    'nj', 'ny', 'nv', 'pa', 'wv', 'oh', 'az', 'co', 'il', 'in', 'ia', 'ks',
    'ky', 'la', 'md', 'ma', 'mi', 'ms', 'mo', 'nh', 'nm', 'nc', 'or', 'ri',
    'tn', 'va', 'vt', 'wy', 'dc',
)

_KNOWN = {
    'dk': 'DraftKings',
    'draft_kings': 'DraftKings',
    'draftkings': 'DraftKings',
    'espn_draft_kings': 'DraftKings',
    'fanduel': 'FanDuel',
    'betrivers': 'BetRivers',
    'betmgm': 'BetMGM',
    'caesars': 'Caesars',
    'williamhill_us': 'Caesars',
    'consensus': 'Consensus',
    'open': 'Open',
    'bovada': 'Bovada',
    'carbon': 'Carbon',
    'bet365': 'bet365',
    'espn_bet': 'ESPN Bet',
    'fanatics': 'Fanatics',
    'pinnacle': 'Pinnacle',
    'novig': 'Novig',
    'fliff': 'Fliff',
    'lowvig': 'LowVig',
    'mybookie': 'MyBookie',
    'betonline': 'BetOnline',
    'betparx': 'BetParx',
    'bally_bet': 'Bally Bet',
    'hard_rock_bet': 'Hard Rock',
    'kalshi': 'Kalshi',
    'polymarket': 'Polymarket',
    'prophetx': 'ProphetX',
}


def pretty_sportsbook(raw: str) -> str:
    """Human-facing sportsbook name — brand only, no state (no NJ/NY/…)."""
    s = (raw or '').strip()
    if not s:
        return s
    for prefix in ('actionnetwork_', 'espn_', 'an_', 'tog_', 'bovada_'):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
            break
    s = re.sub(r'_\d+$', '', s)
    key = s.lower().replace(' ', '_')
    # Strip trailing state codes: betmgm_nj -> betmgm, dk_nj -> dk
    parts = key.split('_')
    if len(parts) >= 2 and parts[-1] in _STATE_SUFFIXES:
        key = '_'.join(parts[:-1])
    if key in _KNOWN:
        return _KNOWN[key]
    # Fallback: strip trailing state word from title-cased leftover
    title = key.replace('_', ' ').title()
    title = re.sub(
        r'\s+(Nj|Ny|Nv|Pa|Wv|Oh|Az|Co|Il|In|Ia|Ks|Ky|La|Md|Ma|Mi|Ms|Mo|Nh|Nm|Nc|Or|Ri|Tn|Va|Vt|Wy|Dc)$',
        '',
        title,
        flags=re.IGNORECASE,
    )
    return title.strip() or s
