-- Rebuild target schema: same structure as schema.sql plus conservative FK constraints.
-- Used only by maintenance.rebuild_db() when creating a fresh snapshot copy.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS events (
    event_uid TEXT PRIMARY KEY,
    sport TEXT NOT NULL,
    league TEXT NOT NULL,
    participant_ids TEXT,
    start_at TEXT,
    market_close_at TEXT,
    mapping_confidence REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
);

CREATE TABLE IF NOT EXISTS canonical_events (
    event_uid TEXT PRIMARY KEY,
    sport TEXT NOT NULL,
    league TEXT NOT NULL,
    participant_ids TEXT NOT NULL,
    start_at TEXT NOT NULL,
    mapping_confidence REAL NOT NULL,
    market_close_at TEXT
);

CREATE TABLE IF NOT EXISTS participants (
    participant_id TEXT PRIMARY KEY,
    sport TEXT NOT NULL,
    display_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid TEXT NOT NULL,
    bookmaker TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    UNIQUE (bookmaker, source_event_id)
);

CREATE TABLE IF NOT EXISTS market_types (
    market TEXT PRIMARY KEY,
    sport TEXT,
    description TEXT,
    outcomes TEXT
);

CREATE TABLE IF NOT EXISTS odds_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid TEXT NOT NULL,
    bookmaker TEXT NOT NULL,
    market TEXT NOT NULL,
    outcome TEXT NOT NULL,
    line REAL,
    odds_decimal REAL NOT NULL,
    observed_at TEXT NOT NULL,
    source_event_id TEXT,
    source_url TEXT,
    adapter_version TEXT NOT NULL,
    is_live INTEGER NOT NULL DEFAULT 0 CHECK (is_live IN (0, 1)),
    line_key REAL NOT NULL DEFAULT -1e308,
    payload_hash TEXT,
    market_version TEXT,
    correction_type TEXT,
    supersedes INTEGER,
    run_id TEXT,
    source_scope TEXT NOT NULL DEFAULT 'prematch',
    UNIQUE (event_uid, bookmaker, market, outcome, line_key, observed_at, adapter_version)
);
CREATE INDEX IF NOT EXISTS idx_odds_snapshots_event_observed ON odds_snapshots (event_uid, observed_at);

CREATE TABLE IF NOT EXISTS results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uid TEXT NOT NULL,
    participant_a TEXT,
    participant_b TEXT,
    score TEXT,
    league TEXT,
    event_date TEXT,
    source TEXT,
    comment TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    UNIQUE (event_uid, source)
);

CREATE TABLE IF NOT EXISTS feature_values (
    event_uid TEXT NOT NULL,
    feature TEXT NOT NULL,
    value REAL NOT NULL,
    source TEXT NOT NULL,
    as_of TEXT NOT NULL,
    transform_version TEXT NOT NULL,
    PRIMARY KEY (event_uid, feature, as_of, transform_version)
);

CREATE TABLE IF NOT EXISTS model_runs (
    run_id TEXT PRIMARY KEY,
    features_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    metrics_json TEXT
);

CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prediction_id TEXT UNIQUE,
    model_run_id TEXT REFERENCES model_runs(run_id) ON DELETE SET NULL,
    event_uid TEXT NOT NULL,
    market TEXT NOT NULL,
    outcome TEXT NOT NULL,
    line REAL,
    model_prob REAL NOT NULL,
    odds_decimal REAL,
    bookmaker TEXT,
    observed_at TEXT NOT NULL,
    decision_observed_at TEXT,
    event_start_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    closing_odds REAL,
    clv REAL,
    actual_outcome INTEGER,
    settled_at TEXT,
    raw_model_prob REAL,
    market_prob REAL,
    market_coverage INTEGER,
    market_observed_at TEXT,
    reasons_json TEXT
);

CREATE TABLE IF NOT EXISTS prediction_outcomes (
    prediction_id TEXT PRIMARY KEY REFERENCES predictions(prediction_id) ON DELETE CASCADE,
    event_uid TEXT NOT NULL,
    market TEXT NOT NULL,
    outcome TEXT NOT NULL,
    model_prob REAL NOT NULL,
    odds_decimal REAL,
    actual INTEGER NOT NULL,
    brier REAL NOT NULL,
    log_loss REAL NOT NULL,
    clv REAL,
    settled_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prediction_outcomes_event ON prediction_outcomes(event_uid);
CREATE INDEX IF NOT EXISTS idx_predictions_event ON predictions(event_uid);
CREATE INDEX IF NOT EXISTS idx_predictions_model_run ON predictions(model_run_id);
CREATE INDEX IF NOT EXISTS idx_predictions_clv ON predictions(clv) WHERE clv IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_results_source_date ON results(source, event_date);

CREATE TABLE IF NOT EXISTS prediction_result_links (
    prediction_event_uid TEXT NOT NULL,
    result_event_uid TEXT NOT NULL,
    confidence REAL NOT NULL,
    PRIMARY KEY (prediction_event_uid, result_event_uid)
);

CREATE TABLE IF NOT EXISTS score_distributions (
    event_uid TEXT NOT NULL,
    model_run_id TEXT NOT NULL REFERENCES model_runs(run_id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('empirical', 'markov', 'blend')),
    observed_at TEXT NOT NULL,
    distribution_json TEXT NOT NULL,
    p1_prob REAL NOT NULL,
    blend_weight REAL NOT NULL DEFAULT 0.5,
    PRIMARY KEY (event_uid, model_run_id, provider)
);
CREATE INDEX IF NOT EXISTS idx_score_distributions_run ON score_distributions(model_run_id);

CREATE TABLE IF NOT EXISTS adapter_health (
    bookmaker TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    last_success TEXT,
    error_count INTEGER NOT NULL DEFAULT 0,
    adapter_version TEXT NOT NULL,
    last_error TEXT,
    rows_last_poll INTEGER,
    payload_hash TEXT,
    freshness_sec REAL,
    rows_parsed INTEGER,
    rows_dropped INTEGER,
    parse_errors INTEGER
);

CREATE TABLE IF NOT EXISTS closing_lines (
    event_uid TEXT NOT NULL,
    market TEXT NOT NULL,
    line REAL,
    outcome TEXT NOT NULL,
    odds_closing REAL NOT NULL,
    bookmaker TEXT,
    captured_at TEXT NOT NULL,
    PRIMARY KEY (event_uid, market, line, outcome)
);

CREATE TABLE IF NOT EXISTS closing_lines_book (
    event_uid TEXT NOT NULL,
    market TEXT NOT NULL,
    line REAL,
    outcome TEXT NOT NULL,
    bookmaker TEXT NOT NULL,
    odds_closing REAL NOT NULL,
    captured_at TEXT NOT NULL,
    PRIMARY KEY (event_uid, market, line, outcome, bookmaker)
);

CREATE TABLE IF NOT EXISTS bets (
    bet_id TEXT PRIMARY KEY,
    prediction_id TEXT NOT NULL,
    event_uid TEXT NOT NULL,
    market TEXT NOT NULL,
    line REAL,
    outcome TEXT NOT NULL,
    stake REAL NOT NULL,
    odds_taken REAL NOT NULL,
    bookmaker TEXT,
    placed_at TEXT NOT NULL,
    settled_at TEXT,
    result INTEGER,
    pnl REAL,
    bankroll_before REAL,
    bankroll_after REAL,
    notes TEXT,
    risk_status TEXT,
    risk_reasons TEXT
);
CREATE INDEX IF NOT EXISTS idx_bets_event ON bets(event_uid);
CREATE INDEX IF NOT EXISTS idx_bets_pending ON bets(settled_at) WHERE settled_at IS NULL;

CREATE TABLE IF NOT EXISTS bankroll (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    amount REAL NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT OR IGNORE INTO bankroll(id, amount, updated_at) VALUES (1, 0, strftime('%Y-%m-%dT%H:%M:%f+00:00','now'));

CREATE TABLE IF NOT EXISTS tournaments (
    tournament_key TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    tour TEXT,
    surface TEXT,
    court_pace_index REAL,
    altitude_m REAL,
    ball_brand TEXT,
    ball_speed_factor REAL,
    ball_softness REAL,
    notes TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    snapshots_total INTEGER NOT NULL,
    snapshots_added INTEGER NOT NULL,
    canonical_events_total INTEGER NOT NULL,
    canonical_events_added INTEGER NOT NULL,
    predictions_total INTEGER NOT NULL,
    predictions_added INTEGER NOT NULL,
    outcomes_settled_total INTEGER NOT NULL,
    outcomes_settled INTEGER NOT NULL,
    model_backend TEXT,
    data_version TEXT,
    model_version TEXT
);

CREATE TABLE IF NOT EXISTS event_observations (
    event_uid TEXT NOT NULL,
    source TEXT NOT NULL,
    source_event_id TEXT,
    source_scope TEXT NOT NULL DEFAULT 'live' CHECK (source_scope IN ('prematch', 'live')),
    observed_at TEXT NOT NULL,
    status TEXT,
    score_json TEXT,
    payload_hash TEXT,
    PRIMARY KEY (event_uid, source, observed_at, payload_hash)
);

CREATE TABLE IF NOT EXISTS event_source_map (
    event_uid TEXT NOT NULL,
    source TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (event_uid, source, source_event_id)
);

CREATE TABLE IF NOT EXISTS sackmann_matches (
    tour TEXT NOT NULL,
    tourney_id TEXT,
    tourney_name TEXT,
    surface TEXT,
    draw_size INTEGER,
    tourney_level TEXT,
    tourney_date TEXT,
    match_num INTEGER,
    winner_id INTEGER,
    winner_name TEXT,
    loser_id INTEGER,
    loser_name TEXT,
    score TEXT,
    best_of INTEGER,
    round TEXT,
    minutes INTEGER,
    w_ace INTEGER, w_df INTEGER, w_svpt INTEGER, w_1stIn INTEGER, w_1stWon INTEGER, w_2ndWon INTEGER, w_SvGms INTEGER, w_bpSaved INTEGER, w_bpFaced INTEGER,
    l_ace INTEGER, l_df INTEGER, l_svpt INTEGER, l_1stIn INTEGER, l_1stWon INTEGER, l_2ndWon INTEGER, l_SvGms INTEGER, l_bpSaved INTEGER, l_bpFaced INTEGER,
    is_retirement INTEGER NOT NULL DEFAULT 0,
    winner_rank INTEGER,
    winner_rank_points INTEGER,
    loser_rank INTEGER,
    loser_rank_points INTEGER,
    PRIMARY KEY (tour, tourney_id, match_num, winner_id, loser_id)
);
