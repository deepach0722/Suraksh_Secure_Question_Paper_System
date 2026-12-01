-- Add encrypted payload storage while retaining existing columns for additive
-- deployment and explicit, resumable migration of historical plaintext rows.
ALTER TABLE question_bank_questions
    ADD COLUMN IF NOT EXISTS content_ciphertext BYTEA,
    ADD COLUMN IF NOT EXISTS content_security_metadata JSONB;

ALTER TABLE question_classification_attempts
    ADD COLUMN IF NOT EXISTS result_record_id TEXT,
    ADD COLUMN IF NOT EXISTS result_ciphertext BYTEA,
    ADD COLUMN IF NOT EXISTS result_security_metadata JSONB;
