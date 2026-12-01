-- Durable extracted question banks and Revised Bloom's classification results.
-- Apply after 001_center_hierarchy.sql.

CREATE TABLE IF NOT EXISTS question_banks (
    bank_id TEXT PRIMARY KEY,
    owner_center_id INTEGER REFERENCES exam_centers(id) ON DELETE SET NULL,
    filename TEXT NOT NULL,
    source_path TEXT NOT NULL,
    source_sha256 CHAR(64) NOT NULL,
    status TEXT NOT NULL DEFAULT 'PROCESSING'
        CHECK (status IN ('PROCESSING', 'COMPLETE', 'FAILED')),
    question_count INTEGER NOT NULL CHECK (question_count >= 0),
    approved_count INTEGER NOT NULL DEFAULT 0 CHECK (approved_count >= 0),
    held_count INTEGER NOT NULL DEFAULT 0 CHECK (held_count >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS question_bank_questions (
    question_id TEXT PRIMARY KEY,
    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
    source_number INTEGER NOT NULL,
    source_reference JSONB NOT NULL DEFAULT '{}'::jsonb,
    question_text TEXT NOT NULL,
    formatted JSONB NOT NULL DEFAULT '{}'::jsonb,
    unit TEXT,
    marks NUMERIC(8, 2) CHECK (marks IS NULL OR marks > 0),
    classification_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (classification_status IN ('PENDING', 'CLASSIFYING', 'APPROVED', 'HELD')),
    bloom_level TEXT CHECK (bloom_level IS NULL OR bloom_level IN
        ('Remember', 'Understand', 'Apply', 'Analyze', 'Evaluate', 'Create')),
    confidence DOUBLE PRECISION CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    confidence_scores JSONB NOT NULL DEFAULT '{}'::jsonb,
    explanation TEXT,
    evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
    verification_status TEXT,
    verification_bloom_level TEXT CHECK (verification_bloom_level IS NULL OR verification_bloom_level IN
        ('Remember', 'Understand', 'Apply', 'Analyze', 'Evaluate', 'Create')),
    verification_confidence DOUBLE PRECISION CHECK
        (verification_confidence IS NULL OR verification_confidence BETWEEN 0 AND 1),
    validation_result JSONB NOT NULL DEFAULT '{}'::jsonb,
    hold_reason TEXT,
    classifier_model TEXT,
    verifier_model TEXT,
    classified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (bank_id, ordinal)
);

CREATE TABLE IF NOT EXISTS question_classification_attempts (
    attempt_id BIGSERIAL PRIMARY KEY,
    bank_id TEXT NOT NULL REFERENCES question_banks(bank_id) ON DELETE CASCADE,
    question_id TEXT NOT NULL REFERENCES question_bank_questions(question_id) ON DELETE CASCADE,
    attempt_type TEXT NOT NULL CHECK
        (attempt_type IN ('CLASSIFIER', 'VERIFIER', 'RECLASSIFIER')),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    model_name TEXT,
    result JSONB,
    validation_errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS question_banks_owner_idx
    ON question_banks(owner_center_id);
CREATE INDEX IF NOT EXISTS question_bank_questions_bank_idx
    ON question_bank_questions(bank_id, ordinal);
CREATE INDEX IF NOT EXISTS question_bank_questions_status_idx
    ON question_bank_questions(bank_id, classification_status);
CREATE INDEX IF NOT EXISTS question_classification_attempts_question_idx
    ON question_classification_attempts(question_id, attempt_id);
