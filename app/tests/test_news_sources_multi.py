"""News is multi-source: GDELT throttled under its rate limit, Google News RSS
parsed and attributed, duplicates counted once, chunked Ollama odds review."""
import importlib.util
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import odin_nfl.sources.news as news

ROOT = Path(__file__).resolve().parents[1]

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Cowboys star ruled out vs Eagles - ESPN</title><link>https://x/1</link>
<pubDate>Tue, 17 Nov 2026 18:00:00 GMT</pubDate><source url="https://espn.com">ESPN</source></item>
<item><title>Cowboys QB questionable with ankle - CBS Sports</title><link>https://x/2</link>
<pubDate>Tue, 17 Nov 2026 19:00:00 GMT</pubDate><source url="https://cbssports.com">CBS Sports</source></item>
<item><title>Eagles WR ruled out for Sunday - NBC</title><link>https://x/3</link>
<pubDate>Tue, 17 Nov 2026 19:00:00 GMT</pubDate><source url="https://nbc.com">NBC</source></item>
</channel></rss>"""


class _Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_google_news_rss_parsed_tagged_and_source_suffix_removed(monkeypatch):
    monkeypatch.setattr(news, 'urlopen', lambda req, timeout=None: _Resp(RSS))
    obs = news.GoogleNewsRssClient().search_team('Dallas Cowboys')
    arts = obs.payload['articles']
    assert [a['title'] for a in arts] == ['Cowboys star ruled out vs Eagles', 'Cowboys QB questionable with ankle']
    assert 'out' in arts[0]['tags'] and 'questionable' in arts[1]['tags']
    assert '"Dallas Cowboys"' in obs.payload['query']
    # A headline that never names the club is not evidence about it.
    assert obs.payload['rejected_unattributed'] == 1


def test_duplicate_story_across_feeds_counts_once():
    arts = [{'title': 'Cowboys star ruled out', 'url': 'a'}, {'title': 'Cowboys Star Ruled Out!', 'url': 'b'},
            {'title': 'Other story', 'url': 'c'}]
    assert [a['url'] for a in news.dedupe_articles(arts)] == ['a', 'c']


def test_gdelt_spaces_calls_and_retries_429(monkeypatch):
    t = [100.0]; slept = []
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(t[0])
        if len(calls) == 1:
            raise HTTPError(req.full_url, 429, 'Too Many Requests', {}, None)
        return _Resp(json.dumps({'articles': [{'title': 'Bills WR limited practice', 'url': 'u'}]}).encode())

    def sleep(s):
        slept.append(s); t[0] += s

    monkeypatch.setattr(news, 'urlopen', fake_urlopen)
    news.GdeltNewsClient._last[0] = 0.0
    c = news.GdeltNewsClient(min_interval=5.0, sleep=sleep, clock=lambda: t[0])
    obs = c.search_team('Buffalo Bills')
    assert obs.payload['articles'][0]['tags'] == ('limited_practice',)
    assert len(calls) == 2 and calls[1] - calls[0] >= 5.0


def test_gdelt_sequential_respects_budget():
    spec = importlib.util.spec_from_file_location('enrich', ROOT / 'scripts' / 'enrich-context-ollama.py')
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    t = [0.0]

    class C:
        def search_team(self, team, **kw):
            t[0] += 6.0
            return type('O', (), {'payload': {'articles': []}})()

    got, errors, skipped = m._gdelt_sequential(C(), ['BUF', 'DAL', 'KC', 'NE'], 12.0, clock=lambda: t[0])
    assert sorted(got) == ['BUF', 'DAL'] and skipped == ['KC', 'NE'] and errors == []

    class Dead:
        def search_team(self, team, **kw):
            raise TimeoutError('handshake')

    got, errors, skipped = m._gdelt_sequential(Dead(), ['BUF', 'DAL', 'KC', 'NE'], 999.0, breaker=2)
    assert got == {} and len(errors) == 2 and skipped == ['KC', 'NE']


def test_news_score_is_mean_of_sources_not_sum():
    spec = importlib.util.spec_from_file_location('enrich2', ROOT / 'scripts' / 'enrich-context-ollama.py')
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    out = {'articles': [{'title': 'Star ruled out', 'url': '1', 'tags': ['out']}]}
    espn = {'DAL': out}
    google = {'DAL': {'articles': [{'title': 'STAR RULED OUT', 'url': '2', 'tags': ['out']},
                                   {'title': 'Star ruled out!!', 'url': '3', 'tags': ['out']}]}}
    only_espn = m._multi_source_score('DAL', {}, {}, espn)
    both = m._multi_source_score('DAL', {}, google, espn)
    assert only_espn == -0.25
    # Google's two copies of one story dedupe to one; mean keeps the ESPN-only scale.
    assert both == -0.25
    assert m._multi_source_score('KC', {}, google, espn) == 0.0


def test_odds_review_is_chunked_and_retries_bad_json():
    spec = importlib.util.spec_from_file_location('val', ROOT / 'scripts' / 'validate-odds-ollama.py')
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    payload = [{'id': str(i), 'home_team': 'A', 'away_team': 'B', 'bookmakers': []} for i in range(9)]
    seen = []

    def review(chunk, model):
        seen.append(len(json.loads(chunk)))
        if len(seen) == 1:
            return [], 'ollama_bad_json: {"flags":['
        return [], 'ok'

    flags, summary = m.ollama_review_chunked(payload, 'x', review=review)
    assert sum(seen[1:]) == 9 and seen[0] == m.OLLAMA_CHUNK_EVENTS
    assert not summary.startswith('ollama_') and summary.startswith('3/3 chunks reviewed')
