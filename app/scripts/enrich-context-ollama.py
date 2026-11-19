#!/usr/bin/env python3
"""GDELT headlines + Ollama GPU -> smart availability context for ODIN sims."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from odin_nfl.live_providers import TEAM_ABBR_TO_NAME, _news_score
from odin_nfl.sources.news import GdeltNewsClient, EspnTeamNewsClient, GoogleNewsRssClient, _availability_tags, dedupe_articles
from odin_nfl.sources.ollama_client import DEFAULT_MODEL, ollama_generate_json

SKIP_OLLAMA = os.environ.get('ODIN_SMART_INPUTS_SKIP_OLLAMA', '') in ('1', 'true', 'yes')
# GDELT's TLS handshake alone takes ~12 s from Ichabod; 8 s always timed out.
GDELT_TIMEOUT = float(os.environ.get('ODIN_GDELT_TIMEOUT', '30'))
GDELT_BREAKER = max(1, int(os.environ.get('ODIN_GDELT_BREAKER', '2')))
# GDELT is rate limited (one call per ODIN_GDELT_MIN_INTERVAL seconds), so it
# is queried team by team within this wall-clock budget; teams it does not
# reach are still covered by Google News and ESPN.
GDELT_BUDGET_S = float(os.environ.get('ODIN_GDELT_BUDGET', '150'))
OLLAMA_CHUNK_SIZE = max(1, int(os.environ.get('ODIN_SMART_OLLAMA_CHUNK', '2')))
OLLAMA_TIMEOUT = float(os.environ.get('ODIN_SMART_OLLAMA_TIMEOUT', '60'))
SEASON_TYPE = os.environ.get('ODIN_SEASON_TYPE', 'REG').upper()


def _load_events(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding='utf-8'))
    if isinstance(payload, dict) and 'events' in payload:
        payload = payload['events']
    if not isinstance(payload, list):
        raise ValueError('odds JSON must be a list of events')
    return payload


def _canon_abbr(value: str) -> str:
    abbr = str(value or '').upper().strip()
    return {'WSH': 'WAS', 'JAC': 'JAX', 'LA': 'LAR'}.get(abbr, abbr)


def _merge_schedule_events(events: list[dict]) -> list[dict]:
    """Ensure every REG slate game has context, even if books lag a couple matchups."""
    season = int(os.environ.get('ODIN_SEASON') or 2026)
    season_type = os.environ.get('ODIN_SEASON_TYPE', 'REG').upper()
    week_env = str(os.environ.get('ODIN_WEEK') or 'auto').strip().lower()
    try:
        from odin_nfl.live import detect_active_week
        from odin_nfl.sources.nflverse import NflverseLoader
        frame = NflverseLoader().schedules(seasons=season)
        rows = frame.to_dicts() if hasattr(frame, 'to_dicts') else frame.to_dict(orient='records')
        if week_env in ('', 'auto'):
            week = detect_active_week(rows, season=season, season_type=season_type)
        else:
            week = int(week_env)
    except Exception as exc:
        print(f'SMART_CONTEXT_WARN: schedule merge skipped ({type(exc).__name__}: {exc})', file=sys.stderr)
        return events
    by_pair = {}
    for event in events:
        away = _canon_abbr(event.get('away_team'))
        home = _canon_abbr(event.get('home_team'))
        if away and home:
            row = dict(event)
            row['away_team'] = away
            row['home_team'] = home
            by_pair[(away, home)] = row
    added = 0
    for row in rows:
        try:
            if int(row.get('season') or 0) != season:
                continue
            if str(row.get('game_type') or '').upper() != season_type:
                continue
            if int(row.get('week') or -1) != week:
                continue
        except Exception:
            continue
        away = _canon_abbr(row.get('away_team'))
        home = _canon_abbr(row.get('home_team'))
        if not away or not home or (away, home) in by_pair:
            continue
        by_pair[(away, home)] = {
            'id': f'{season}_{week:02d}_{away}_{home}',
            'away_team': away,
            'home_team': home,
            'commence_time': str(row.get('gameday') or row.get('gametime') or ''),
            'bookmakers': [],
            'source': 'nflverse_schedule_fill',
        }
        added += 1
    merged = list(by_pair.values())
    if added:
        print(
            f'SMART_CONTEXT: filled {added} schedule games missing from odds '
            f'(week={week} total={len(merged)})',
            file=sys.stderr,
        )
    return merged


def _headlines(payload: dict) -> list[str]:
    titles: list[str] = []
    seen: set[str] = set()
    for article in payload.get('articles', []) or []:
        title = str(article.get('title') or '').strip()
        if not title or title in seen:
            continue
        seen.add(title)
        titles.append(title)
    return titles[:10]


def _find_ollama_row(away: str, home: str, ollama_games: dict[str, dict]) -> dict:
    direct = ollama_games.get(_norm_matchup(f'{away}@{home}'))
    if direct is not None:
        return direct
    flipped = ollama_games.get(_norm_matchup(f'{home}@{away}'))
    if flipped is None:
        return {}
    return {
        'home_availability': flipped.get('away_availability'),
        'away_availability': flipped.get('home_availability'),
        'home_note': flipped.get('away_note', ''),
        'away_note': flipped.get('home_note', ''),
    }


def _chunks(rows: list[dict], size: int) -> list[list[dict]]:
    return [rows[i : i + size] for i in range(0, len(rows), size)]


def _norm_matchup(value: str) -> str:
    return str(value or '').replace(' ', '').upper()


def _clamp(score: float) -> float:
    return max(-0.6, min(0.2, float(score)))


def _blend(keyword: float, ollama: float) -> float:
    return _clamp(0.35 * keyword + 0.65 * ollama)


def _fetch_gdelt(client: GdeltNewsClient, abbr: str) -> dict:
    team = TEAM_ABBR_TO_NAME.get(abbr, abbr)
    obs = client.search_team(team, timespan='3d', max_records=25)
    return obs.payload if isinstance(obs.payload, dict) else {}


def _fetch_google(client: GoogleNewsRssClient, abbr: str) -> dict:
    team = TEAM_ABBR_TO_NAME.get(abbr, abbr)
    obs = client.search_team(team, timespan='3d', max_records=25)
    return obs.payload if isinstance(obs.payload, dict) else {}


def _gdelt_sequential(client, teams: list[str], budget_s: float, clock=None,
                      breaker: int = GDELT_BREAKER) -> tuple[dict, list[str], list[str]]:
    """Query GDELT one team at a time (its rate limit) until the budget runs out.

    After ``breaker`` consecutive failures (HTTP 429 or handshake timeouts),
    the rest of the slate is skipped for this run instead of burning the budget."""
    import time
    clock = clock or time.monotonic
    start = clock()
    got: dict[str, dict] = {}
    errors: list[str] = []
    skipped: list[str] = []
    fails = 0
    for abbr in teams:
        if clock() - start >= budget_s or fails >= breaker:
            skipped.append(abbr)
            continue
        try:
            got[abbr] = _fetch_gdelt(client, abbr)
            fails = 0
        except Exception as exc:
            fails += 1
            errors.append(f'gdelt:{abbr}:{type(exc).__name__}:{exc}')
    return got, errors, skipped


def _multi_source_score(abbr: str, *sources: dict) -> float:
    """Mean of each working source's keyword score for one team.

    The keyword scale was set when ESPN was the only feed; summing headlines
    from several feeds would make well-covered teams look more injured just
    because more outlets wrote about them. Averaging per source keeps the
    scale and lets the feeds corroborate (or dilute) each other. Duplicate
    stories inside a source count once."""
    scores = [_news_score({'articles': dedupe_articles(src[abbr].get('articles') or [])})
              for src in sources if abbr in src and (src[abbr].get('articles') is not None)
              and src[abbr].get('articles')]
    return sum(scores) / len(scores) if scores else 0.0


def _fetch_espn_news() -> dict[str, dict]:
    req = Request(
        'https://site.api.espn.com/apis/site/v2/sports/football/nfl/news?limit=100',
        headers={'User-Agent': 'ODIN-LINEFORGE-NFL/0.3', 'Accept': 'application/json'},
    )
    with urlopen(req, timeout=15) as response:
        payload = json.load(response)
    by_team = {abbr: {'articles': []} for abbr in TEAM_ABBR_TO_NAME}
    for article in payload.get('articles', []) or []:
        headline = str(article.get('headline') or '')
        description = str(article.get('description') or '')
        category_text = ' '.join(str(x.get('description') or x.get('name') or '') for x in article.get('categories', []) or [])
        searchable = f'{headline} {description} {category_text}'.lower()
        links = article.get('links') or {}
        web = links.get('web') if isinstance(links, dict) else {}
        url = str((web or {}).get('href') or '')
        for abbr, full_name in TEAM_ABBR_TO_NAME.items():
            full=full_name.lower()
            # Category attribution is strongest. Fall back only to the full
            # club name in article copy; nickname/city roundups contaminate
            # unrelated teams and must not become availability evidence.
            if full not in category_text.lower() and full not in f'{headline} {description}'.lower():
                continue
            by_team[abbr]['articles'].append({
                'url': url, 'title': headline, 'description': description,
                'seen_at': article.get('published') or article.get('lastModified') or '',
                'domain': 'espn.com', 'language': 'English', 'source_country': 'US',
                'tags': list(_availability_tags(f'{headline} {description}')),
            })
    return by_team


def _build_prompt(rows: list[dict]) -> str:
    return (
        'You are an NFL availability analyst. Read GDELT headlines for each matchup. '
        f'Season type: {SEASON_TYPE}. Evaluate confirmed injuries, availability, role, and lineup changes. '
        'For each game return home_availability and away_availability as floats from -0.6 (major injury/out) '
        'to +0.2 (clean/returns). Use keyword baselines as anchors but adjust from headlines. '
        'Reply ONLY valid JSON: {"games":[{"matchup":"AWY@HOM","home_availability":float,'
        '"away_availability":float,"home_note":"short","away_note":"short"}]}\n\n'
        f'SLATE:\n{json.dumps(rows, separators=(",", ":"))}'
    )


def main(argv: list[str] | None = None) -> int:
    if SEASON_TYPE != 'REG':
        print(f'SMART_CONTEXT_FAIL REGULAR_SEASON_ONLY (requested={SEASON_TYPE})', file=sys.stderr)
        return 64
    parser = argparse.ArgumentParser(description='Enrich NFL slate context with GDELT + Ollama GPU')
    parser.add_argument('odds_path', type=Path, help='espn-current.json path')
    parser.add_argument('--out', type=Path, default=None)
    parser.add_argument('--model', default=DEFAULT_MODEL)
    args = parser.parse_args(argv)

    out_path = args.out or args.odds_path.parent / 'smart-context.json'
    checked_at = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')

    try:
        events = _merge_schedule_events(_load_events(args.odds_path))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        report = {'ok': False, 'checked_at': checked_at, 'error': str(exc), 'games': {}}
        out_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(f'SMART_CONTEXT_FAIL unreadable {args.odds_path}: {exc}', file=sys.stderr)
        return 1

    client = GdeltNewsClient(timeout=GDELT_TIMEOUT)
    gdelt: dict[str, dict] = {}
    source_errors: list[str] = []
    try:
        espn = _fetch_espn_news()
        espn_ok = True
    except Exception as exc:
        espn = {abbr: {'articles': []} for abbr in TEAM_ABBR_TO_NAME}
        espn_ok = False
        source_errors.append(f'espn:{type(exc).__name__}:{exc}')
    gdelt_ok = 0
    slate_rows: list[dict] = []
    games_out: dict[str, dict] = {}

    teams=sorted({str(event.get(side) or '').upper() for event in events for side in ('away_team','home_team')} - {''})
    # Google News RSS for every team (parallel, fast) while GDELT runs team by
    # team under its rate limit. Both are attributed by a quoted club-name query.
    google: dict[str, dict] = {}
    google_ok = 0
    with ThreadPoolExecutor(max_workers=min(8,max(1,len(teams)))+1) as pool:
        gdelt_future=pool.submit(_gdelt_sequential,client,teams,GDELT_BUDGET_S)
        futures={pool.submit(_fetch_google,GoogleNewsRssClient(),abbr):abbr for abbr in teams}
        for future in as_completed(futures):
            abbr=futures[future]
            try:
                google[abbr]=future.result(); google_ok+=1
            except Exception as exc:
                google[abbr]={'articles': []}
                source_errors.append(f'google_news:{abbr}:{type(exc).__name__}:{exc}')
        gdelt_got, gdelt_errors, gdelt_skipped = gdelt_future.result()
    gdelt.update(gdelt_got); gdelt_ok=len(gdelt_got)
    source_errors.extend(gdelt_errors)
    source_errors.extend(f'gdelt:{abbr}:skipped_budget_or_breaker' for abbr in gdelt_skipped)
    # Per-team ESPN news (one retry) for every team: a third independent feed.
    # A team is unverified only when every news source failed for it.
    unverified_teams=[]
    espn_team_ok=0
    team_news=EspnTeamNewsClient(name_to_abbr={v.lower():k for k,v in TEAM_ABBR_TO_NAME.items()})
    for abbr in teams:
        fetched=None
        for attempt in range(2):
            try:
                fetched=team_news.search_team(abbr,timespan='3d',max_records=50).payload
                break
            except Exception as exc:
                source_errors.append(f'espn_team:{abbr}#{attempt+1}:{type(exc).__name__}:{exc}')
        google_failed=any(e.startswith(f'google_news:{abbr}:') for e in source_errors)
        if fetched is None:
            if abbr not in gdelt and google_failed:
                unverified_teams.append(abbr)
        else:
            espn_team_ok+=1
            espn.setdefault(abbr,{'articles':[]})
            espn[abbr]={'articles':[*(espn[abbr].get('articles') or []),*list(fetched.get('articles') or [])]}

    for event in events:
        away = _canon_abbr(event.get('away_team'))
        home = _canon_abbr(event.get('home_team'))
        if not away or not home:
            continue
        matchup = f'{away}@{home}'
        home_payload={'articles': dedupe_articles([*(gdelt.get(home, {}).get('articles') or []),
                                                   *(google.get(home, {}).get('articles') or []),
                                                   *(espn.get(home, {}).get('articles') or [])])}
        away_payload={'articles': dedupe_articles([*(gdelt.get(away, {}).get('articles') or []),
                                                   *(google.get(away, {}).get('articles') or []),
                                                   *(espn.get(away, {}).get('articles') or [])])}
        keyword_home = _multi_source_score(home, gdelt, google, espn)
        keyword_away = _multi_source_score(away, gdelt, google, espn)
        slate_rows.append(
            {
                'matchup': matchup,
                'keyword_home': keyword_home,
                'keyword_away': keyword_away,
                'home_headlines': _headlines(home_payload),
                'away_headlines': _headlines(away_payload),
            }
        )

    ollama_error = None
    ollama_games: dict[str, dict] = {}
    if not SKIP_OLLAMA and slate_rows:
        errors: list[str] = []
        for chunk in _chunks(slate_rows, OLLAMA_CHUNK_SIZE):
            parsed, err = None, None
            for attempt in (1, 2):
                parsed, err = ollama_generate_json(
                    _build_prompt(chunk),
                    model=args.model,
                    num_predict=700,
                    timeout=OLLAMA_TIMEOUT,
                )
                if not err and parsed and (parsed.get('games') or []):
                    break
                if parsed is not None and not (parsed.get('games') or []):
                    err = 'ollama_empty_games'
            if err:
                errors.append(err)
            if not parsed:
                continue
            for row in parsed.get('games') or []:
                matchup = _norm_matchup(str(row.get('matchup') or ''))
                if matchup:
                    ollama_games[matchup] = row
        if errors and not ollama_games:
            ollama_error = errors[0]
        elif errors:
            ollama_error = '; '.join(errors[:2])

    news_label = '+'.join(n for n, ok in (('espn', espn_ok), ('gdelt', gdelt_ok > 0), ('google_news', google_ok > 0)) if ok) + '-keywords'
    for row in slate_rows:
        matchup = row['matchup']
        away, home = matchup.split('@', 1)
        keyword_home = float(row['keyword_home'])
        keyword_away = float(row['keyword_away'])
        # The LLM is an auditor/extractor only. It cannot numerically alter a
        # forecast; deterministic tagged evidence is the sole input.
        home_score = _clamp(keyword_home)
        away_score = _clamp(keyword_away)
        source = news_label
        games_out[matchup] = {
            'matchup': matchup,
            'home_team': home,
            'away_team': away,
            'home_availability': home_score,
            'away_availability': away_score,
            'keyword_home': keyword_home,
            'keyword_away': keyword_away,
            'source': source,
            'evidence_count': len(row.get('home_headlines') or []) + len(row.get('away_headlines') or []),
            'home_evidence_headlines': list(row.get('home_headlines') or []),
            'away_evidence_headlines': list(row.get('away_headlines') or []),
        }

    evidence_games=sum(1 for row in games_out.values() if int(row.get('evidence_count') or 0)>0)
    # A successful query with no relevant team story is valid evidence of
    # absence; do not force unrelated headlines onto every team.
    context_ready=bool(games_out) and len(games_out)==len(slate_rows) and espn_ok
    report = {
        'ok': context_ready,
        'context_ready': context_ready,
        'checked_at': checked_at,
        'season_type': SEASON_TYPE,
        'events': len(slate_rows),
        'ollama_model': None if SKIP_OLLAMA else args.model,
        'ollama_error': ollama_error,
        'ollama_games_parsed': len(ollama_games),
        'ollama_authority': 'audit_only_no_numeric_weight',
        'news_sources': {'espn_ok':espn_ok,'gdelt_teams_ok':gdelt_ok,'google_news_teams_ok':google_ok,'espn_team_news_ok':espn_team_ok,'teams':len(teams),
                         'sources_working':sum(1 for ok in (espn_ok, gdelt_ok > 0, google_ok > 0) if ok),
                         'errors':source_errors[:40],'unverified_teams':sorted(unverified_teams)},
        'team_attribution':'exact_full_name_or_espn_category',
        'evidence_games': evidence_games,
        'games': games_out,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    ollama_count = sum(1 for g in games_out.values() if g.get('source') == 'ollama+gdelt')
    print(
        f'SMART_CONTEXT events={len(slate_rows)} ollama_games={ollama_count} '
        f'out={out_path} err={ollama_error or "none"}'
    )
    return 0 if context_ready else 3


if __name__ == '__main__':
    raise SystemExit(main())
