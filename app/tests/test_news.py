from odin_nfl.sources.news import normalize_gdelt_articles, build_team_news_query


def test_gdelt_news_normalizer_preserves_provenance_and_tags_availability_language():
    payload={'articles':[{'url':'https://example.com/a','title':'Bills QB limited at practice with ankle injury','seendate':'20260909T180000Z','domain':'example.com','language':'English','sourcecountry':'United States'}]}
    articles=normalize_gdelt_articles(payload)
    assert len(articles)==1
    assert articles[0].domain=='example.com'
    assert {'injury','limited_practice'} <= set(articles[0].tags)


def test_team_news_query_targets_injury_role_and_surface_context():
    q=build_team_news_query('Buffalo Bills',['Josh Allen','James Cook'])
    assert 'Buffalo Bills' in q
    assert 'Josh Allen' in q
    assert 'injury' in q
    assert 'turf' in q
