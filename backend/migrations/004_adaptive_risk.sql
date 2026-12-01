-- Additive adaptive-risk persistence. Apply after 003_topics_blueprints_generated_papers.sql.
-- Existing login history is preserved; location identifiers are stored only as keyed hashes.
ALTER TABLE login_risk_events
    ADD COLUMN IF NOT EXISTS trusted_location_hash CHAR(64);

CREATE TABLE IF NOT EXISTS login_risk_locks (
    actor_hash CHAR(64) PRIMARY KEY,
    locked_until TIMESTAMPTZ NOT NULL,
    risk_level TEXT NOT NULL CHECK (risk_level IN ('HIGH', 'CRITICAL')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS login_risk_locks_expiry_idx
    ON login_risk_locks(locked_until);

CREATE TABLE IF NOT EXISTS auth_rate_limit_buckets (
    bucket_hash CHAR(64) PRIMARY KEY,
    window_started_at TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL CHECK (attempts > 0),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS auth_rate_limit_buckets_expiry_idx
    ON auth_rate_limit_buckets(expires_at);
