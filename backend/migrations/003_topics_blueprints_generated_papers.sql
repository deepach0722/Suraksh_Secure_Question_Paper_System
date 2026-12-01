-- Add topic metadata and durable, reproducible question-paper blueprints.
-- Apply only to an explicitly selected local development database.
ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS topic TEXT;
ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS topic_status TEXT NOT NULL DEFAULT 'UNKNOWN'
    CHECK (topic_status IN ('HEADING', 'CLASSIFIED', 'UNKNOWN'));
ALTER TABLE question_bank_questions ADD COLUMN IF NOT EXISTS topic_confidence DOUBLE PRECISION
    CHECK (topic_confidence IS NULL OR topic_confidence BETWEEN 0 AND 1);

CREATE TABLE IF NOT EXISTS generated_papers (
    paper_id TEXT PRIMARY KEY,
    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id),
    owner_center_id INTEGER REFERENCES exam_centers(id) ON DELETE SET NULL,
    exam_name TEXT NOT NULL,
    blueprint JSONB NOT NULL,
    selected_question_ids JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'GENERATED',
    security_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS generated_papers_owner_idx ON generated_papers(owner_center_id);

CREATE TABLE IF NOT EXISTS login_risk_events (
    event_id BIGSERIAL PRIMARY KEY,
    actor_hash CHAR(64) NOT NULL,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    ip_address INET NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('SUCCESS', 'FAILURE', 'RISK_DENIED')),
    risk_score INTEGER NOT NULL CHECK (risk_score BETWEEN 0 AND 100),
    risk_level TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS login_risk_actor_time_idx ON login_risk_events(actor_hash, created_at DESC);
CREATE INDEX IF NOT EXISTS login_risk_ip_time_idx ON login_risk_events(ip_address, created_at DESC);

CREATE TABLE IF NOT EXISTS paper_view_sessions (
    session_hash CHAR(64) PRIMARY KEY,
    paper_id TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id),
    center_id INTEGER NOT NULL REFERENCES exam_centers(id),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'ENDED', 'EXPIRED', 'FAILED')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_view_sessions_expiry_idx ON paper_view_sessions(expires_at);
