-- Smart Pot: skema usulan untuk SQLite kosong.
-- Aktifkan foreign_keys pada setiap koneksi aplikasi.
PRAGMA foreign_keys = ON;
BEGIN;

CREATE TABLE boards (
    board_id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    architecture TEXT NOT NULL CHECK (architecture IN ('edge', 'cloud'))
);

CREATE TABLE telemetry (
    id INTEGER PRIMARY KEY,
    board_id INTEGER NOT NULL REFERENCES boards(board_id),
    message_id TEXT,
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    soil_pct REAL CHECK (soil_pct BETWEEN 0 AND 100),
    temp_c REAL,
    humidity_pct REAL CHECK (humidity_pct BETWEEN 0 AND 100),
    light_lux REAL CHECK (light_lux >= 0),
    pump_status INTEGER CHECK (pump_status IN (0, 1)),
    payload_json TEXT CHECK (payload_json IS NULL OR json_valid(payload_json)),
    UNIQUE (board_id, message_id)
);
CREATE INDEX telemetry_history ON telemetry(board_id, observed_at, id);

CREATE TABLE runs (
    run_id TEXT PRIMARY KEY NOT NULL,
    test_type TEXT NOT NULL CHECK (test_type IN ('replay', 'quick_snapshot')),
    network_type TEXT NOT NULL CHECK (network_type IN ('lan', 'internet')),
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('preparing', 'running', 'completed', 'failed', 'stopped')),
    manifest_json TEXT NOT NULL CHECK (json_valid(manifest_json))
);

CREATE TABLE results (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    board_id INTEGER NOT NULL REFERENCES boards(board_id),
    attempt_no INTEGER NOT NULL CHECK (attempt_no >= 1),
    sample_id INTEGER CHECK (sample_id >= 0),
    architecture TEXT NOT NULL CHECK (architecture IN ('edge', 'cloud')),
    lag1 REAL,
    lag2 REAL,
    lag3 REAL,
    pump_lag1 REAL,
    temp_c REAL,
    humidity_pct REAL,
    light_lux REAL,
    hour_sin REAL,
    hour_cos REAL,
    estimation_pct REAL,
    input_timestamp TEXT,
    soil_moisture_pct REAL CHECK (soil_moisture_pct BETWEEN 0 AND 100),
    timing_scope TEXT CHECK (timing_scope IN ('feature_to_estimate', 'inference_only', 'publish_to_reply')),
    lag_imputed INTEGER CHECK (lag_imputed IN (0, 1)),
    pump_lag_imputed INTEGER CHECK (pump_lag_imputed IN (0, 1)),
    feature_us INTEGER CHECK (feature_us >= 0),
    inference_us INTEGER CHECK (inference_us >= 0),
    server_inference_us INTEGER CHECK (server_inference_us >= 0),
    response_us INTEGER CHECK (response_us >= 0),
    tx_payload_bytes INTEGER CHECK (tx_payload_bytes >= 0),
    rx_payload_bytes INTEGER CHECK (rx_payload_bytes >= 0),
    status TEXT NOT NULL CHECK (status IN ('ok', 'timeout', 'error', 'stopped', 'invalid_response', 'model_mismatch')),
    failure_reason TEXT,
    PRIMARY KEY (run_id, board_id, attempt_no),
    UNIQUE (run_id, architecture, sample_id),
    CHECK ((status = 'ok' AND estimation_pct IS NOT NULL AND failure_reason IS NULL
        AND lag1 IS NOT NULL AND lag2 IS NOT NULL AND lag3 IS NOT NULL
        AND pump_lag1 IS NOT NULL AND temp_c IS NOT NULL AND humidity_pct IS NOT NULL
        AND light_lux IS NOT NULL AND hour_sin IS NOT NULL AND hour_cos IS NOT NULL)
        OR (status <> 'ok' AND length(trim(coalesce(failure_reason, ''))) > 0))
);

CREATE VIEW replay_data AS
SELECT s.test_type AS source, r.run_id, r.sample_id AS record_id, r.architecture,
       r.input_timestamp AS timestamp, r.status, r.failure_reason,
       r.estimation_pct, r.soil_moisture_pct,
       r.lag1, r.lag2, r.lag3, r.pump_lag1, r.temp_c,
       r.humidity_pct, r.light_lux, r.hour_sin, r.hour_cos
FROM results r JOIN runs s ON s.run_id = r.run_id
WHERE s.test_type = 'replay';

CREATE VIEW quick_snapshot_data AS
SELECT s.test_type AS source, r.run_id, r.attempt_no AS record_id, r.architecture,
       r.input_timestamp AS timestamp, r.status, r.failure_reason,
       r.estimation_pct, r.soil_moisture_pct,
       r.lag1, r.lag2, r.lag3, r.pump_lag1, r.temp_c,
       r.humidity_pct, r.light_lux, r.hour_sin, r.hour_cos,
       r.lag_imputed, r.pump_lag_imputed
FROM results r JOIN runs s ON s.run_id = r.run_id
WHERE s.test_type = 'quick_snapshot';

CREATE VIEW benchmark_performance AS
SELECT s.test_type AS source, r.run_id,
       CASE WHEN s.test_type = 'replay' THEN r.sample_id ELSE r.attempt_no END AS record_id,
       r.architecture, r.input_timestamp AS timestamp, r.status, r.failure_reason,
       r.timing_scope, r.feature_us, r.inference_us, r.server_inference_us, r.response_us,
       r.tx_payload_bytes, r.rx_payload_bytes
FROM results r JOIN runs s ON s.run_id = r.run_id;

COMMIT;

