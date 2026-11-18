CREATE TABLE IF NOT EXISTS games(
    game_id TEXT PRIMARY KEY,
    week INTEGER NOT NULL,
    season INTEGER NOT NULL,
    commence_time TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS feature_snapshots(
    feature_snapshot_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(game_id),
    observed_at TEXT NOT NULL,
    feature_hash TEXT NOT NULL UNIQUE,
    values_json TEXT NOT NULL,
    missing_json TEXT NOT NULL,
    sources_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS core_forecasts(
    forecast_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(game_id),
    feature_snapshot_id TEXT NOT NULL REFERENCES feature_snapshots(feature_snapshot_id),
    created_at TEXT NOT NULL,
    model_version TEXT NOT NULL,
    model_hash TEXT NOT NULL,
    feature_hash TEXT NOT NULL,
    market_used_in_core INTEGER NOT NULL CHECK(market_used_in_core=0),
    expected_home_score REAL NOT NULL,
    expected_away_score REAL NOT NULL,
    expected_margin REAL NOT NULL,
    expected_total REAL NOT NULL,
    home_win_probability REAL NOT NULL,
    simulation_json TEXT NOT NULL,
    contributions_json TEXT NOT NULL,
    UNIQUE(game_id, feature_snapshot_id, model_hash)
);

CREATE TABLE IF NOT EXISTS market_quotes(
    quote_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(game_id),
    market_type TEXT NOT NULL,
    selection TEXT NOT NULL,
    sportsbook TEXT NOT NULL,
    price_american INTEGER NOT NULL,
    line REAL,
    observed_at TEXT NOT NULL,
    source TEXT NOT NULL,
    UNIQUE(game_id, market_type, selection, sportsbook, price_american, line, observed_at)
);

CREATE TABLE IF NOT EXISTS market_decisions(
    decision_id TEXT PRIMARY KEY,
    forecast_id TEXT NOT NULL REFERENCES core_forecasts(forecast_id),
    quote_id TEXT NOT NULL REFERENCES market_quotes(quote_id),
    fair_probability REAL NOT NULL,
    market_probability REAL,
    edge REAL,
    ev REAL NOT NULL,
    tier TEXT NOT NULL,
    reason_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS parlays(
    parlay_id TEXT PRIMARY KEY,
    week INTEGER NOT NULL,
    leg_count INTEGER NOT NULL,
    legs_json TEXT NOT NULL,
    joint_probability REAL NOT NULL,
    fair_decimal REAL NOT NULL,
    quoted_decimal REAL,
    ev REAL,
    dependence_method TEXT NOT NULL,
    quality_label TEXT NOT NULL,
    weakness_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settlements(
    settlement_id TEXT PRIMARY KEY,
    game_id TEXT NOT NULL REFERENCES games(game_id),
    actual_home INTEGER NOT NULL,
    actual_away INTEGER NOT NULL,
    settled_at TEXT NOT NULL,
    revision INTEGER NOT NULL,
    UNIQUE(game_id, revision)
);

CREATE TABLE IF NOT EXISTS evaluations(
    evaluation_id TEXT PRIMARY KEY,
    forecast_id TEXT NOT NULL REFERENCES core_forecasts(forecast_id),
    settlement_id TEXT NOT NULL REFERENCES settlements(settlement_id),
    winner_correct INTEGER NOT NULL,
    brier REAL NOT NULL,
    logloss REAL NOT NULL,
    margin_error REAL NOT NULL,
    total_error REAL NOT NULL,
    residual_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(forecast_id, settlement_id)
);

CREATE TABLE IF NOT EXISTS audit_records(
    audit_id TEXT PRIMARY KEY,
    sequence_no INTEGER NOT NULL UNIQUE,
    record_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    record_hash TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS model_versions(
    model_id TEXT PRIMARY KEY,
    version TEXT NOT NULL UNIQUE,
    model_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('candidate','active','retired')),
    created_at TEXT NOT NULL,
    artifact_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    training_rows INTEGER NOT NULL,
    validation_rows INTEGER NOT NULL,
    promotion_eligible INTEGER NOT NULL,
    approved_by TEXT,
    promoted_at TEXT
);

CREATE TABLE IF NOT EXISTS source_snapshots(
    source_snapshot_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    capability TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(source, capability, payload_hash)
);

CREATE TABLE IF NOT EXISTS game_metadata(
    game_id TEXT PRIMARY KEY REFERENCES games(game_id),
    season_type TEXT NOT NULL,
    roof TEXT NOT NULL DEFAULT '',
    surface TEXT NOT NULL DEFAULT '',
    home_rest REAL,
    away_rest REAL,
    uncertainty REAL NOT NULL DEFAULT 0.0
);

-- Immutable publication evidence; grading is updated separately from the pick itself.
CREATE TABLE IF NOT EXISTS published_predictions(
    pick_id TEXT PRIMARY KEY,
    season INTEGER NOT NULL,
    week INTEGER NOT NULL,
    game_id TEXT NOT NULL,
    category TEXT NOT NULL,
    report_generated_at TEXT NOT NULL,
    kickoff_at TEXT NOT NULL,
    model_version TEXT NOT NULL,
    selection_json TEXT NOT NULL,
    price_american INTEGER,
    fair_probability REAL,
    source_file TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_published_predictions_scope ON published_predictions(season,week,category);
CREATE TABLE IF NOT EXISTS prediction_grades(
    pick_id TEXT PRIMARY KEY REFERENCES published_predictions(pick_id),
    grade TEXT NOT NULL CHECK(grade IN ('WIN','LOSS','PUSH','PENDING','EXCLUDED_LATE')),
    graded_at TEXT NOT NULL,
    unit_profit REAL,
    details_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS betting_policy_versions(
    policy_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('candidate','active','retired')),
    fingerprint TEXT NOT NULL UNIQUE,
    parameters_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bet_ledger(
    entry_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('RECOMMENDED','PLACED')),
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    times_recommended INTEGER NOT NULL DEFAULT 1,
    season INTEGER,
    week INTEGER,
    game_id TEXT NOT NULL,
    kickoff_at TEXT,
    market_type TEXT NOT NULL,
    selection TEXT NOT NULL,
    line REAL,
    sportsbook TEXT,
    price_american INTEGER NOT NULL,
    fair_probability REAL,
    push_probability REAL,
    market_probability REAL,
    edge REAL,
    ev REAL,
    tier TEXT,
    full_kelly REAL,
    kelly_fraction REAL,
    stake REAL NOT NULL,
    bankroll_at_entry REAL,
    unit_size REAL,
    decision_id TEXT,
    report_generated_at TEXT,
    close_price_american INTEGER,
    close_line REAL,
    close_observed_at TEXT,
    close_market_probability REAL,
    clv_price REAL,
    clv_line REAL,
    result TEXT,
    profit REAL,
    settled_at TEXT,
    notes TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS bet_ledger_one_recommendation
    ON bet_ledger(season, week, game_id, market_type, selection) WHERE kind='RECOMMENDED';

